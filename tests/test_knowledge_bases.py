import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import knowledge_bases as api
from app.models import Base, KnowledgeDocument, User


class KnowledgeBaseTests(unittest.TestCase):
    def setUp(self):
        # 只使用内存数据库，不连接真实 MySQL。
        engine = create_engine("sqlite+pysqlite:///:memory:")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)

        self.db = Session(engine)
        self.addCleanup(self.db.close)

        self.user_a = User(
            username="test_a",
            hashed_password="unused",
        )
        self.user_b = User(
            username="test_b",
            hashed_password="unused",
        )
        self.db.add_all([self.user_a, self.user_b])
        self.db.commit()

    def create_library(self, owner, name):
        return api.create_knowledge_base(
            payload=api.KnowledgeBaseCreate(name=name),
            db=self.db,
            current_user=owner,
        )

    def test_create_and_list_only_own_libraries(self):
        library_a = self.create_library(self.user_a, "A的知识库")
        self.create_library(self.user_b, "B的知识库")

        self.assertEqual(library_a.user_id, self.user_a.id)

        result = api.list_knowledge_bases(
            page=1,
            size=20,
            db=self.db,
            current_user=self.user_a,
        )

        self.assertEqual(result["total"], 1)
        self.assertEqual(
            [item.id for item in result["items"]],
            [library_a.id],
        )

    def test_other_user_cannot_read_or_rename(self):
        library = self.create_library(self.user_a, "原名称")
        library_id = library.id

        with self.assertRaises(HTTPException) as caught:
            api.read_knowledge_base(
                knowledge_base_id=library_id,
                db=self.db,
                current_user=self.user_b,
            )
        self.assertEqual(caught.exception.status_code, 404)

        with self.assertRaises(HTTPException) as caught:
            api.rename_knowledge_base(
                knowledge_base_id=library_id,
                payload=api.KnowledgeBaseCreate(name="越权修改"),
                db=self.db,
                current_user=self.user_b,
            )
        self.assertEqual(caught.exception.status_code, 404)

        self.db.refresh(library)
        self.assertEqual(library.name, "原名称")

    def test_owner_can_read_and_rename(self):
        library = self.create_library(self.user_a, "旧名称")
        library_id = library.id

        result = api.read_knowledge_base(
            knowledge_base_id=library_id,
            db=self.db,
            current_user=self.user_a,
        )
        self.assertEqual(result.name, "旧名称")

        result = api.rename_knowledge_base(
            knowledge_base_id=library_id,
            payload=api.KnowledgeBaseCreate(name="新名称"),
            db=self.db,
            current_user=self.user_a,
        )

        self.assertEqual(result.id, library_id)
        self.db.refresh(library)
        self.assertEqual(library.name, "新名称")

    def test_other_user_cannot_delete(self):
        library = self.create_library(self.user_a, "不能被别人删除")
        library_id = library.id

        with self.assertRaises(HTTPException) as caught:
            api.delete_knowledge_base(
                knowledge_base_id=library_id,
                db=self.db,
                current_user=self.user_b,
            )

        self.assertEqual(caught.exception.status_code, 404)

        result = api.read_knowledge_base(
            knowledge_base_id=library_id,
            db=self.db,
            current_user=self.user_a,
        )
        self.assertEqual(result.name, "不能被别人删除")

    def test_owner_can_delete_only_once(self):
        library = self.create_library(self.user_a, "删除测试")
        library_id = library.id

        result = api.delete_knowledge_base(
            knowledge_base_id=library_id,
            db=self.db,
            current_user=self.user_a,
        )
        self.assertEqual(result["message"], "知识库已删除")

        with self.assertRaises(HTTPException) as caught:
            api.read_knowledge_base(
                knowledge_base_id=library_id,
                db=self.db,
                current_user=self.user_a,
            )
        self.assertEqual(caught.exception.status_code, 404)

        with self.assertRaises(HTTPException) as caught:
            api.delete_knowledge_base(
                knowledge_base_id=library_id,
                db=self.db,
                current_user=self.user_a,
            )
        self.assertEqual(caught.exception.status_code, 404)

    def test_cannot_delete_library_with_documents(self):
        library = self.create_library(self.user_a, "有文档的知识库")
        library_id = library.id

        document = KnowledgeDocument(
            original_name="测试.txt",
            storage_name="test_document.txt",
            size=10,
            knowledge_base_id=library_id,
        )
        self.db.add(document)
        self.db.commit()
        document_id = document.id

        with self.assertRaises(HTTPException) as caught:
            api.delete_knowledge_base(
                knowledge_base_id=library_id,
                db=self.db,
                current_user=self.user_a,
            )

        self.assertEqual(caught.exception.status_code, 409)
        self.assertIsNotNone(self.db.get(KnowledgeDocument, document_id))

        result = api.read_knowledge_base(
            knowledge_base_id=library_id,
            db=self.db,
            current_user=self.user_a,
        )
        self.assertEqual(result.id, library_id)

    def test_cannot_rename_missing_library(self):    
        with self.assertRaises(HTTPException) as caught:
            api.rename_knowledge_base(
                knowledge_base_id=9999,
                payload=api.KnowledgeBaseCreate(name="新名称"),
                db=self.db,
                current_user=self.user_a,
            )
        self.assertEqual(caught.exception.status_code, 404)

    def test_cannot_read_missing_library(self):
     with self.assertRaises(HTTPException) as caught:
      api.read_knowledge_base(
          knowledge_base_id=9999,
          db=self.db,
          current_user=self.user_a,
      )
     self.assertEqual(caught.exception.status_code,404)

    def test_stats_empty_library(self):
        # 准备：创建属于用户 A 的知识库，不添加文档
        library = self.create_library(self.user_a, "空知识库")

        # 执行：查询这个知识库的统计信息
        result = api.read_knowledge_base_stats(
            knowledge_base_id=library.id,
            db=self.db,
            current_user=self.user_a,
        )

        # 检查：身份信息正确，统计值为 0
        self.assertEqual(result["id"], library.id)
        self.assertEqual(result["name"], "空知识库")
        self.assertEqual(result["document_count"], 0)
        self.assertEqual(result["total_bytes"], 0)

    def test_stats_multiple_documents(self):
        library =self.create_library(self.user_a,"多文档知识库")
        document=KnowledgeDocument(
            original_name="doc1.txt",
            storage_name="doc1_storage.txt",
            size=100,
            knowledge_base_id=library.id,
        )
        self.db.add(document)
        document2=KnowledgeDocument(
            original_name="doc2.txt",
            storage_name="doc2_storage.txt",
            size=200,
            knowledge_base_id=library.id,
        )
        self.db.add(document2)
        self.db.commit()
        other_library  =self.create_library(self.user_a,"文档知识库")
       

        document2=KnowledgeDocument(
                    original_name="doc3.txt",
                    storage_name="doc3_storage.txt",
                    size=999,
                    knowledge_base_id=other_library .id,
                )
        self.db.add(document2)
        self.db.commit()
        result = api.read_knowledge_base_stats(
            knowledge_base_id=library.id,
            db=self.db,
            current_user=self.user_a,
       )

        with self.assertRaises(HTTPException) as caught:
            api.read_knowledge_base_stats(
                knowledge_base_id=other_library.id,
                db=self.db,
                current_user=self.user_b,
            )
        self.assertEqual(caught.exception.status_code, 404)
    
        with self.assertRaises(HTTPException) as caught:
              api.read_knowledge_base_stats(
                  knowledge_base_id=9999,
                  db=self.db,
                  current_user=self.user_a,
              )
        self.assertEqual(caught.exception.status_code,404)    
        self.assertEqual(result["id"], library.id)
        self.assertEqual(result["name"], "多文档知识库")
        self.assertEqual(result["document_count"], 2)
        self.assertEqual(result["total_bytes"], 300)  