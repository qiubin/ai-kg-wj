import tempfile
from pathlib import Path

import pytest

from app.db.database import Database
from app.services.graph_template_group_service import GraphTemplateGroupService


@pytest.fixture
def service():
    with tempfile.TemporaryDirectory() as directory:
        yield GraphTemplateGroupService(Database(Path(directory) / 'groups.db'))


def test_defaults_and_empty_new_category_persist(service):
    assert [group['id'] for group in service.list_groups()] == ['disease', 'tcm', 'shared']
    created = service.create_group('  康复  ')
    reloaded = GraphTemplateGroupService(Database(service.db.path))
    assert created == reloaded.list_groups()[-1]
    assert created['name'] == '康复'


def test_rename_keeps_identity_and_survives_reinitialization(service):
    renamed = service.rename_group('tcm', '中医病证')
    # A fresh table initializer must preserve renamed built-in categories.
    service._create_table()
    assert renamed['id'] == 'tcm' and renamed['name'] == '中医病证'
    # 重命名返回完整包配置；重新初始化后保持。
    assert renamed == service.get_group('tcm')
    assert renamed in service.list_groups()
    assert len(service.list_groups()) == 3


def test_pack_config_crud_and_readiness(service):
    # 种子包自带字典域（疾病 8 源，中医 K_KNOWLEDGE TYPE=24）。
    disease = service.get_group('disease')
    assert 'ICD10_DICT' in disease['dict_sources'] and 'exam_basis' in disease['categories']
    tcm = service.get_group('tcm')
    assert tcm['dict_sources'] == ['TCM_KNOWLEDGE'] and tcm['categories'] == ['tcm']
    # 公共组保持纯编辑分组。
    assert service.get_group('shared')['categories'] == []

    # 更新包配置：默认模板 + 描述；未传 name 不改名。
    updated = service.update_group('disease', config={
        'categories': disease['categories'], 'dict_sources': disease['dict_sources'],
        'default_template_id': 'tpl_biz_Disease', 'description': '疾病域',
    })
    assert updated['name'] == '疾病'
    assert updated['default_template_id'] == 'tpl_biz_Disease'

    # readiness：包内 category 行数（空库 = 0 行 = 未就绪，不报错）。
    readiness = service.pack_readiness('disease')
    assert readiness['default_template_id'] == 'tpl_biz_Disease'
    assert {item['category'] for item in readiness['categories']} == set(disease['categories'])
    assert all(item['rows'] == 0 and not item['ready'] for item in readiness['categories'])
    assert all(item['imported'] is False for item in readiness['sources'])

    # 内置包清空字典域被拒（包退化为空壳）。
    with pytest.raises(ValueError, match='字典'):
        service.update_group('tcm', config={'categories': [], 'dict_sources': []})


def test_duplicates_are_rejected_without_changing_original(service):
    with pytest.raises(ValueError, match='已存在'):
        service.create_group('疾病')
    with pytest.raises(ValueError, match='已存在'):
        service.rename_group('tcm', '疾病')
    kept = next(g for g in service.list_groups() if g['id'] == 'tcm')
    assert kept['name'] == '中医'


@pytest.mark.parametrize('name', ['', '   ', '中' * 41])
def test_invalid_names_are_rejected(service, name):
    with pytest.raises(ValueError, match='1–40'):
        service.create_group(name)


def test_renaming_missing_category_does_not_create_it(service):
    with pytest.raises(KeyError):
        service.rename_group('missing', '新分类')
    assert len(service.list_groups()) == 3


def test_category_and_model_http_roundtrip(service):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.knowledge import router, get_template_group_service, get_knowledge_center_service
    from app.core.config import Settings
    from app.services.knowledge_center_service import KnowledgeCenterService

    directory = service.db.path.parent
    settings = Settings(_env_file=None, data_dir=directory, sqlite_path=service.db.path,
                        upload_dir=directory / 'uploads', parsed_dir=directory / 'parsed')
    knowledge = KnowledgeCenterService(service.db, settings)
    app = FastAPI()
    app.include_router(router, prefix='/api')
    app.dependency_overrides[get_template_group_service] = lambda: service
    app.dependency_overrides[get_knowledge_center_service] = lambda: knowledge
    with TestClient(app) as client:
        response = client.post('/api/knowledge/template-groups', json={'name': '测试分类'})
        assert response.status_code == 200
        group = response.json()
        assert group['enabled_rule_categories'] == []
        configured = client.put('/api/knowledge/template-groups/' + group['id'], json={
            'enabled_rule_categories': ['differential'],
        })
        assert configured.status_code == 200
        assert configured.json()['enabled_rule_categories'] == ['differential']
        assert client.put('/api/knowledge/template-groups/' + group['id'], json={
            'enabled_rule_categories': ['unknown'],
        }).status_code == 400
        model = {'name': '测试模型', 'template_type': 'graph', 'payload': {
            'management_group': group['id'],
            'node_classes': [{'classCode': 'TestNode', 'className': '测试模型', 'properties': []}],
            'relation_templates': [],
        }}
        created = client.post('/api/knowledge/templates', json=model)
        assert created.status_code == 200
        model_id = created.json()['id']
        renamed = client.put('/api/knowledge/template-groups/' + group['id'], json={'name': '重命名分类'})
        assert renamed.status_code == 200
        assert renamed.json()['id'] == group['id']
        assert renamed.json()['enabled_rule_categories'] == ['differential']
        listing = client.get('/api/knowledge/templates?template_type=graph').json()
        saved = next(item for item in listing if item['id'] == model_id)
        assert saved['payload']['management_group'] == group['id']
        model['name'] = '修改后的模型'
        updated = client.put('/api/knowledge/templates/' + model_id, json=model)
        assert updated.status_code == 200
        assert updated.json()['name'] == '修改后的模型'
        assert client.post('/api/knowledge/template-groups', json={'name': '重命名分类'}).status_code == 400
        assert client.put('/api/knowledge/template-groups/missing', json={'name': '未知'}).status_code == 404
