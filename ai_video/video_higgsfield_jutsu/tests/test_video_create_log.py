from hashlib import sha256
import json
from types import SimpleNamespace

import asyncio

import pymysql
import pytest
from PIL import Image

from ai_video.video_higgsfield_jutsu.python_backend.storage.job_repository import VideoJobs
from ai_video.video_higgsfield_jutsu.python_backend.storage.media_archive import MediaArchive
from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_database import UsageDatabase
from ai_video.video_higgsfield_jutsu.python_backend.scenario.sessions import ScenarioSessions
from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_registration import (
    begin_scenario_usage, prepare_previs_usage, prepare_video_usage, record_video_usage,
    registration_options, video_source_usage,
)
from ai_video.video_higgsfield_jutsu.python_backend.usage.video_create_log_delivery import submit_video_creation
from ai_video.video_higgsfield_jutsu.python_backend.usage.video_create_log_images import (
    completed_video_url, completed_guide_url, publish_video_log_guide, save_guide_image_sample,
)
from ai_video.video_higgsfield_jutsu.python_backend.usage.video_create_log import _video_model_fields


@pytest.mark.parametrize("model, expected", [
    ("wan2.0", "wan2.0"),
    ("wan2.0-video", "wan2.0-video"),
    ("wan3.0", "wan-3.0"),
    ("wan3.0-video", "wan-3.0"),
    ("wan-3.0", "wan-3.0"),
    ("happywan", "happywan"),
])
def test_video_log_preserves_distinct_wan_model_ids(model, expected):
    fields = _video_model_fields({"provider": "wan", "model": model, "region": "singapore"})
    assert fields["video_model"] == expected


def test_replicate_happywan_uses_frontend_model_id():
    assert _video_model_fields({"provider": "replicate_video", "model": "alibaba/happywan"}) == {
        "video_model": "happywan",
    }


@pytest.mark.parametrize(
    "database, selected, state, expected",
    [
        ("aniestkh", True, "completed", True),
        ("aniestkh", None, "completed", True),
        ("aniestkh", False, "completed", False),
        ("aniestkh", True, "failed", False),
        ("dev_user", True, "completed", True),
        ("dev_user", None, "completed", True),
        ("dev_user", False, "completed", False),
        ("customer_db", True, "completed", True),
        ("customer_db", False, "completed", False),
        ("customer_db", True, "failed", False),
    ],
)
def test_completed_video_log_uses_same_database_and_checkbox_as_usage(tmp_path, database, selected, state, expected):
    delivery = UsageDatabase(
        {key: "test" for key in ("MARIA_DB_HOST", "MARIA_DB_PORT", "MARIA_DB_USER", "MARIA_DB_PASSWORD")},
        tmp_path / "outbox.sqlite3",
    )
    job_id = "92e6c430-c208-43a1-9053-b9d54938a578"
    body = {} if selected is None else {"usageLogEnabled": selected}
    registration = registration_options(body, database=database)
    job = {
        "id": job_id, "state": state, "source": {"jobId": "source"},
        "options": {
            **registration, "usageDbName": database,
            "usageMemberId": "member", "workSettings": {"chatbotid": "bot"},
            "videoLogDevice": "m", "stylesheetSelection": [1],
            "videoLogImagePrompt": "시나리오 원본 요청",
            "videoLogMemberName": "요청 회원",
            "provider": "replicate_video", "model": "minimax/h3", "resolution": "768P",
            "prompt": "추가 요청사항:\n# 창가의 아침\n\n장면 1. 창가를 바라본다.",
        },
        "metadata": {
            "completedAt": 1797387641.019622, "outputRatio": "16:9",
            "spatialGuides": {"imageModel": "gpt-image-2", "guides": [{"index": 0, "name": "spatial-0.png"}]},
            "ai_usage": [
                {"id": "image", "model": "gpt-image-2", "modality": "image", "total_tokens": 200},
                {"id": "text", "model": "test-text", "modality": "text", "total_tokens": 30},
                {"id": "text", "model": "test-text", "modality": "text", "total_tokens": 30},
            ],
            "videoModelFallback": {"options": {"provider": "wan", "model": "wan3.0-video", "resolution": "720P", "region": "singapore"}},
        },
    }
    store = VideoJobs(tmp_path / 'videos.sqlite3')
    store.create(job_id, job['source'], job['options'], initial_metadata=job['metadata'])
    store.update(job_id, state=state)
    manager = SimpleNamespace(
        store=store,
        service=SimpleNamespace(usage_history={"source": {"id": "source"}}, usage_database=delivery),
    )

    record_video_usage(manager, job_id)
    record_video_usage(manager, job_id)
    queued = delivery.pending()
    assert all(item["database"] == database for item in queued)
    assert any(item["table"] == "AIPRO_API_USAGE_LOG" for item in queued) is registration["usageLogEnabled"]
    rows = [item for item in queued if item["table"] == "chatbot_video_create_log"]
    assert len(rows) == int(expected)
    if expected:
        item = rows[0]
        assert item["database"] == database
        assert item["data"]["chatbot_id"] == "bot"
        assert item["data"]["mb_id"] == "member"
        assert item["data"]["mb_name"] == ""
        assert not {"img_prompt", "img_style", "img_model", "target_image"} & item["data"].keys()
        assert item["data"]["device"] == "p"
        assert item["data"]["img_input_type"] == "shortform"
        assert item["data"]["token"] == "230"
        assert item["data"]["video_model"] == "wan-3.0"
        assert item["data"]["resolution"] == "720P"
        assert item["data"]["ratio"] == "16:9"
        assert item["data"]["video_title"] == "창가의 아침"
        assert item["data"]["video_prompt"] == job["options"]["prompt"]
        assert item["data"]["create_video"] == ""


        repeat_id = 'repeat'
        store.create(repeat_id, job['source'], {**job['options'], 'prompt': 'repeat'},
                     initial_metadata={**job['metadata'], 'completedAt': job['metadata']['completedAt'] + 1})
        store.update(repeat_id, state='completed')
        record_video_usage(manager, repeat_id)
        record_video_usage(manager, repeat_id)
        repeated = [row['data'] for row in delivery.pending() if row['id'] == f'video-create:{repeat_id}']
        assert len(repeated) == 1
        assert repeated[0]['created_at'] != item['data']['created_at']
        assert {k: v for k, v in repeated[0].items() if k != 'created_at'} == {
            **{k: v for k, v in item['data'].items() if k != 'created_at'},
            'video_title': None, 'video_prompt': 'repeat',
            'create_video': '',
        }



@pytest.mark.parametrize('members, expected_name', [
    ([('회원 이름',)], '회원 이름'),
    ([], ''),
    ([('이름 A',), ('이름 B',)], ''),
])
def test_video_create_log_reuses_committed_row_on_delivery_retry(tmp_path, monkeypatch, caplog, members, expected_name):
    inserted = []
    endpoint = 'https://api.replicate.com/v1/models/minimax/h3/predictions'

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, query, params=()):
            self.result = (1,) if query.startswith('SELECT GET_LOCK') else None
            if query.startswith('SELECT log_id'):
                assert params == ('bot', 1 if inserted else None, '',
                                  '/api/video/jobs/test/video', '/api/video/jobs/test/video',
                                  '/previs-video/video-test.mp4', '/previs-video/video-test.mp4',
                                  '/previs-video/test.mp4', '/previs-video/test.mp4')
                self.rows = [(1, '', 'member', expected_name, None, None)] if inserted else []
            if query.startswith('SELECT name'):
                assert 'FROM chatty.chatty_apply_list' in query
                assert params == ('member', 'member')
                self.rows = members
            if query.startswith('INSERT INTO'):
                assert query.startswith('INSERT INTO `chatbot_video_create_log`')
                assert not any(column in query for column in ('img_prompt', 'img_style', 'img_model', 'target_image'))
                inserted.append(params)
                self.lastrowid = 1

        def fetchall(self):
            return self.rows

        def fetchone(self):
            return self.result

    monkeypatch.setattr(pymysql, 'connect', lambda **kwargs: SimpleNamespace(
        cursor=Cursor, commit=lambda: None, close=lambda: None,
    ))
    delivery = UsageDatabase(
        {key: '1' for key in ('MARIA_DB_HOST', 'MARIA_DB_PORT', 'MARIA_DB_USER', 'MARIA_DB_PASSWORD')},
        tmp_path / 'outbox.sqlite3',
    )
    item = {
        'database': 'aniestkh', 'overrideExcludedDatabase': True,
        'table': 'chatbot_video_create_log', 'id': 'video-create:test',
        'data': {'chatbot_id': 'bot', 'create_video': endpoint, 'mb_id': 'member', 'mb_name': ''},
    }
    submit_video_creation(delivery, 'test', item['data'], {
        'db_name': 'aniestkh', 'usageLogEnabled': True, 'usageLogOverride': True,
    })
    legacy = delivery.pending()[0]
    legacy['data'].update(img_prompt='prompt', img_style='photo', img_model='gpt-image-2',
                          target_image='guide', mb_name='frontend name')
    delivery._insert(legacy)
    assert delivery.pending()[0]['videoLogId'] == 1
    with caplog.at_level('INFO', logger='uvicorn.error'):
        asyncio.run(delivery.flush())
    assert inserted == [('bot', '', 'member', expected_name)]
    assert delivery.video_creation_receipts(['test'])['test'] == {'delivered': True, 'logId': 1}
    assert '백엔드 저장 확인 · job=test · DB=aniestkh · 행=1' in caplog.text
    with pytest.raises(ValueError, match='unapproved database'):
        delivery._insert({**item, 'database': 'dev_user', 'overrideExcludedDatabase': False})


def test_completion_enriches_existing_upload_with_legacy_fields(tmp_path, caplog):
    from ai_video.video_higgsfield_jutsu.python_backend.usage.video_create_log_delivery import insert_video_creation

    delivery = UsageDatabase({}, tmp_path / 'outbox.sqlite3')
    url = 'https://example.test/study/uploaded_files/bot/previs-video/video-job.mp4'
    data = {'chatbot_id': 'bot', 'create_video': url, 'mb_id': 'same-member', 'mb_name': '',
            'img_prompt': None, 'credits': None, 'video_model': 'hailuo-03'}
    delivery.enqueue('video-create:job', 'aniestkh', 'chatbot_video_create_log', data, False)
    statements = []
    cursor = SimpleNamespace(
        execute=lambda sql, params: statements.append((sql, params)),
        fetchall=lambda: [('회원 DB 이름',)] if statements[-1][0].startswith('SELECT name') else [
            (520, url, 'same-member', '', None, 'hailuo-03'),
            (521, 'https://example.test/api/video/jobs/job/video', 'same-member', '기존 이름', '', 'wan-3.0'),
        ],
    )
    assert insert_video_creation(cursor, delivery.pending()[0], delivery._db)
    assert statements[-1] == (
        'UPDATE `chatbot_video_create_log` SET `mb_name`=%s WHERE log_id=%s',
        ('회원 DB 이름', 520),
    )
    assert delivery.video_creation_receipts(['job'])['job']['logId'] == 520
    assert '기존 행 충돌 · job=job · DB=aniestkh · 선택 행=520 · 실제 모델=hailuo-03' in caplog.text
    assert "(521, 'wan-3.0', '재생 API')" in caplog.text
    assert 'https://example.test' not in caplog.text


def test_completion_credits_exclude_usd_price_estimates():
    from ai_video.video_higgsfield_jutsu.python_backend.usage.video_create_log import _provider_credits

    estimate = {'credits_charged': 0.75, 'raw_usage': {'pricing': {'currency': 'USD'}}}
    metered = {'credits_charged': 12.5}
    assert _provider_credits([{'raw_usage': {'calls': [estimate]}}]) is None
    assert _provider_credits([{'raw_usage': {'calls': [estimate, metered]}}]) == '12.5'


def test_video_log_image_model_is_not_snapshotted():
    body = {'db_name': 'aniestkh', 'usageLogEnabled': True, 'img_model': 'source-image-model'}
    context = {
        'source': {'usageMemberId': 'member'},
        'settings': {'db_name': 'aniestkh'},
        'metadata': {},
        'request_id': 'request',
    }
    options = {}
    asyncio.run(prepare_video_usage(
        None, options, body, previous_job=None, **context,
    ))
    assert 'videoLogImageModel' not in options

    retried = {}
    asyncio.run(prepare_video_usage(
        None, retried, {**body, 'img_model': 'other-model'}, previous_job={'options': options}, **context,
    ))
    assert 'videoLogImageModel' not in retried


def test_video_log_title_is_snapshotted_before_execution():
    body = {'db_name': 'aniestkh', 'usageLogEnabled': True}
    context = {
        'source': {'usageMemberId': 'member'}, 'settings': {'db_name': 'aniestkh'},
        'metadata': {}, 'request_id': 'request',
    }
    options = {'prompt': '카메라 구도를 유지해 주세요.', 'scenePrompt': '# 해안 도로\n\n## 씬 1'}
    asyncio.run(prepare_video_usage(None, options, body, previous_job=None, **context))
    assert options['videoLogTitle'] == '해안 도로'

    retried = {'prompt': '# 다시 계산되면 안 되는 제목'}
    asyncio.run(prepare_video_usage(None, retried, body, previous_job={'options': options}, **context))
    assert retried['videoLogTitle'] == options['videoLogTitle']

    legacy_retry = {'prompt': '# 기존 작업'}
    asyncio.run(prepare_video_usage(None, legacy_retry, body, previous_job={'options': {}}, **context))
    assert 'videoLogTitle' not in legacy_retry



@pytest.mark.parametrize('source_member', [None, 'previs-member'])
def test_saved_member_precedes_video_request_and_is_pinned(source_member):
    body = {'db_name': 'aniestkh', 'usageLogEnabled': True}
    context = {'source': {'usageMemberId': source_member}, 'settings': {'db_name': 'aniestkh'},
               'request_id': 'request'}
    options = {}
    asyncio.run(prepare_video_usage(
        None, options, body, previous_job=None, metadata={'mb_id': 'frontend-member'}, **context,
    ))
    assert options['usageMemberId'] == (source_member or 'frontend-member')

    retried = {}
    asyncio.run(prepare_video_usage(
        None, retried, body, previous_job={'options': options},
        metadata={'mb_id': 'another-member'}, **context,
    ))
    assert retried['usageMemberId'] == options['usageMemberId']


@pytest.mark.parametrize(('db_name', 'domain'), [
    ('aniestkh', 'aniestkh.han.kr'),
    ('dev_user', 'php8.han.kr'),
    ('testchatbot1', 'test.han.kr'),
])
def test_console_saves_sample_png_in_the_existing_chatbot_directory(tmp_path, db_name, domain):
    config = {'VIDEO_LOG_IMAGE_WEB_ROOT': str(tmp_path)}
    chatbot_id = '6a905a5e-e697-43da-b4ab-67484c292eb9'
    parent = tmp_path / domain / '67484c292eb9'
    with pytest.raises(ValueError, match='db_name'):
        save_guide_image_sample(config, '../invalid', chatbot_id)
    with pytest.raises(ValueError, match='chatbotid'):
        save_guide_image_sample(config, db_name, '../invalid')
    with pytest.raises(FileNotFoundError):
        save_guide_image_sample(config, db_name, chatbot_id)
    assert not parent.exists()

    parent.mkdir(parents=True)
    result = save_guide_image_sample(config, db_name, chatbot_id)
    path = f'https://{domain}/study/uploaded_files/67484c292eb9/guide-images'
    assert result == {'created': True, 'path': path, 'samplePath': f'{path}/guide-sample.png'}
    with Image.open(parent / 'guide-images' / 'guide-sample.png') as image:
        assert image.format == 'PNG'
        assert image.size == (320, 180)
    assert save_guide_image_sample(config, db_name, chatbot_id) == {**result, 'created': False}
    assert [file.name for file in (parent / 'guide-images').iterdir()] == ['guide-sample.png']


def test_aniestkh_guide_is_published_to_web_directory(tmp_path, caplog):
    caplog.set_level('INFO', logger='uvicorn.error')
    archive = MediaArchive(tmp_path / 'archive')
    job_id = '92e6c430-c208-43a1-9053-b9d54938a578'
    chatbot_id = '6a905a5e-e697-43da-b4ab-67484c292eb9'
    source = archive.safe_path(f'runtime/wan/{job_id}/guides/spatial-0.png')
    source.parent.mkdir(parents=True)
    Image.new('RGB', (16, 16), 'navy').save(source)
    root = tmp_path / 'web-content'
    relative = f'aniestkh.han.kr/67484c292eb9/guide-images/guide-{job_id}-0.png'
    target = root / relative
    target.parent.parent.mkdir(parents=True)
    metadata = {'spatialGuides': {'imageModel': 'gpt-image-2', 'guides': [
        {'index': 0, 'name': source.name, 'sha256': sha256(source.read_bytes()).hexdigest()},
    ]}}
    config = {'PREVIS_STORAGE_MODE': 'server', 'VIDEO_LOG_IMAGE_WEB_ROOT': str(root)}
    context = {'job_id': job_id, 'db_name': 'aniestkh', 'chatbot_id': chatbot_id, 'config': config, 'archive': archive}
    internal = f'/api/video/jobs/{job_id}/guides/0'
    assert completed_guide_url(metadata, **{**context, 'db_name': 'other'}) == internal
    local = {**context, 'config': {**config, 'PREVIS_STORAGE_MODE': 'local-files'}}
    assert completed_guide_url(metadata, **local) == internal
    assert not target.exists()
    missing_root = {**context, 'config': {**config, 'VIDEO_LOG_IMAGE_WEB_ROOT': str(tmp_path / 'missing')}}
    assert completed_guide_url(metadata, **missing_root) == internal
    assert '단계=저장 폴더 확인' in caplog.text
    assert 'chatbotid의 상위 폴더 또는 운영 컨테이너 마운트를 확인하세요.' in caplog.text
    job = {'id': job_id, 'options': {
        'usageDbName': 'aniestkh', 'usageLogEnabled': False, 'usageLogOverride': True,
        'workSettings': {'chatbotid': chatbot_id},
    }}
    publish_video_log_guide(job, metadata, config=config, archive=archive)
    assert not target.exists()
    assert '[FileUpload] 공간 가이드 저장 생략' in caplog.text
    job['options']['usageLogEnabled'] = True
    publish_video_log_guide(job, metadata, config=local['config'], archive=archive)
    assert not target.exists()
    publish_video_log_guide(job, metadata, config=config, archive=archive)
    assert target.read_bytes() == source.read_bytes()
    fields = completed_guide_url(metadata, **context)
    assert fields == (
        f'https://aniestkh.han.kr/study/uploaded_files/67484c292eb9/guide-images/guide-{job_id}-0.png'
    )
    assert target.read_bytes() == source.read_bytes()
    assert completed_guide_url(metadata, **context) == fields
    assert caplog.text.count('[FileUpload] 공간 가이드 저장 완료') == 1
    assert str(target) in caplog.text

    target.write_bytes(b'existing file')
    assert completed_guide_url(metadata, **context) == internal
    assert target.read_bytes() == b'existing file'


@pytest.mark.parametrize(("directory", "filename"), [("wan", "wan.mp4"), ("video", "result.mp4")])
def test_completed_media_filenames_match_in_both_log_tables(tmp_path, caplog, directory, filename):
    caplog.set_level('INFO', logger='uvicorn.error')
    job_id = '92e6c430-c208-43a1-9053-b9d54938a578'
    chatbot_id = '6a905a5e-e697-43da-b4ab-67484c292eb9'
    archive = MediaArchive(tmp_path / 'a')
    source = archive.safe_path(f'runtime/{directory}/{job_id}/{filename}')
    source.parent.mkdir(parents=True)
    source.write_bytes(b'\x00\x00\x00\x18ftypmp42' + b'video content')
    archive.discover()
    assert archive.path(f'wan-{job_id}') == source
    guide = source.parent / 'guides' / 'spatial-0.png'
    guide.parent.mkdir()
    Image.new('RGB', (16, 16), 'navy').save(guide)
    root = tmp_path / 'web'
    parent = root / 'aniestkh.han.kr' / '67484c292eb9'
    (parent / 'guide-images').mkdir(parents=True)
    config = {key: 'test' for key in ('MARIA_DB_HOST', 'MARIA_DB_PORT', 'MARIA_DB_USER', 'MARIA_DB_PASSWORD')}
    delivery = UsageDatabase(
        {**config, 'PREVIS_STORAGE_MODE': 'server', 'VIDEO_LOG_IMAGE_WEB_ROOT': str(root)},
        tmp_path / 'outbox.sqlite3',
    )
    job = {'id': job_id, 'state': 'completed', 'options': {
        'model': 'wan3.0-video', 'usageDbName': 'aniestkh', 'workSettings': {'chatbotid': chatbot_id},
        'usageLogEnabled': True, 'usageLogOverride': False,
    }, 'metadata': {
        'completedAt': 1797387641.019622, 'spatialGuides': {'guides': [
            {'index': 0, 'name': guide.name, 'sha256': sha256(guide.read_bytes()).hexdigest()},
        ]},
    }}
    manager = SimpleNamespace(store={job_id: job},
                              service=SimpleNamespace(usage_history={}, usage_database=delivery, archive=archive))
    for _ in range(2):
        record_video_usage(manager, job_id)

    target = parent / 'previs-video' / f'video-{job_id}.mp4'
    target_guide = parent / 'guide-images' / f'guide-{job_id}-0.png'
    assert target.read_bytes() == source.read_bytes()
    assert target_guide.read_bytes() == guide.read_bytes()
    assert '[FileUpload] 최종 영상 저장 완료' in caplog.text
    assert '[FileUpload] 최종 영상 기존 파일 확인' in caplog.text
    assert str(target) in caplog.text
    rows = {row['table']: row['data'] for row in delivery.pending()}
    assert len(delivery.pending()) == 2
    completion = rows['chatbot_video_create_log']
    assert completion['create_video'] == (
        f'https://aniestkh.han.kr/study/uploaded_files/67484c292eb9/previs-video/video-{job_id}.mp4'
    )
    files = json.loads(rows['AIPRO_API_USAGE_LOG']['raw_usage'])['output_files']
    assert 'target_image' not in completion
    assert files['image'] == {
        'file_name': target_guide.name,
        'url': f'https://aniestkh.han.kr/study/uploaded_files/67484c292eb9/guide-images/{target_guide.name}',
    }
    assert files['video'] == {'file_name': target.name, 'url': completion['create_video']}
    assert files['gif'] == {'file_name': f'preview-{job_id}.gif',
                            'url': f'/api/video/jobs/{job_id}/gif', 'on_demand': True}



def test_completed_video_logs_fileupload_failure_without_storing_api_url(tmp_path, caplog):
    archive = MediaArchive(tmp_path / 'archive')
    job_id = '92e6c430-c208-43a1-9053-b9d54938a578'
    url = completed_video_url(
        archive, {'PREVIS_STORAGE_MODE': 'server', 'VIDEO_LOG_IMAGE_WEB_ROOT': str(tmp_path / 'web')},
        'aniestkh', '6a905a5e-e697-43da-b4ab-67484c292eb9', job_id,
    )

    assert url == ''
    assert '[FileUpload] 최종 영상 저장 실패' in caplog.text
    assert '단계=원본 MP4 확인' in caplog.text


def test_console_video_recovers_member_and_scope_from_linked_scenario(tmp_path):
    scenarios = ScenarioSessions(tmp_path / 'scenarios')
    service = SimpleNamespace(config={}, usage_database=None, scenarios=scenarios,
                              usage_history={'previs': {'usageMemberId': None, 'workSettings': {
                                  'db_name': 'aniestkh', 'chatbotid': 'scenario-bot',
                              }}})
    settings = {'db_name': 'aniestkh', 'chatbotid': 'scenario-bot', 'mb_id': '  registered-member  ',
                'mb_name': 'frontend scenario name'}
    scenario_usage = asyncio.run(begin_scenario_usage(
        service, settings, job_id='scenario-job', session_id='test-session', request_id='scenario-request',
    ))
    metadata = {'db_name': 'aniestkh', 'chatbotid': 'scenario-bot', 'model': 'scenario-model'}
    session_id = scenarios.save({'settings': metadata, **scenario_usage.snapshot_fields})
    scenario = scenarios.get(session_id)
    job = {'chatModel': 'previs-model', 'scenarioSessionId': session_id}
    asyncio.run(prepare_previs_usage(
        service, job, {}, scenario=scenario, metadata={}, request_id='previs-request',
    ))
    assert job['usageMemberId'] == 'registered-member'
    assert job['workSettings'] == {'model': 'previs-model', 'db_name': 'aniestkh', 'chatbotid': 'scenario-bot'}

    revised = {'chatModel': 'previs-model'}
    asyncio.run(prepare_previs_usage(
        service, revised, {}, scenario=None, revision=job, metadata={}, request_id='revision-request',
    ))
    assert revised['usageMemberId'] == 'registered-member'
    assert revised['usageJobId'] == 'scenario-job'
    assert revised['workSettings'] == job['workSettings']

    reference = {**job, 'usageMemberId': None}
    source = video_source_usage(service, {'jobId': 'previs'}, reference)
    assert source['usageMemberId'] == 'registered-member'
    assert source['usageJobId'] == 'scenario-job'
    options = {}
    asyncio.run(prepare_video_usage(
        service, options, {'usageLogEnabled': True}, source=source, previous_job=None,
        settings=source['workSettings'], metadata={'mb_id': 'different-video-member'}, request_id='video-request',
    ))
    assert options['usageMemberId'] == 'registered-member'
    assert 'usageMemberName' not in scenario
    assert 'videoLogMemberName' not in options
    assert options['usageDbName'] == 'aniestkh'

    different_bot = video_source_usage(service, {'jobId': 'previs'}, {
        **reference, 'workSettings': {**job['workSettings'], 'chatbotid': 'other-bot'},
    })
    assert different_bot['usageMemberId'] is None
    assert different_bot['workSettings']['chatbotid'] == 'other-bot'



@pytest.mark.parametrize(("body", "expected"), [
    ({"db_name": "customer_db"}, True),
    ({"db_name": "customer_db", "usageLogEnabled": False}, False),
    ({"db_name": "aniestkh"}, True),
    ({"db_name": "aniestkh", "usageLogEnabled": False}, False),
    ({"db_name": "aniestkh", "usageLogEnabled": True}, True),
    ({"db_name": "dev_user"}, True),
    ({"db_name": "dev_user", "usageLogEnabled": False}, False),
    ({"db_name": "dev_user", "usageLogOverride": False}, False),
    ({"db_name": "dev_user", "usageLogEnabled": True}, True),
    ({"usageLogEnabled": True}, False),
])
def test_usage_registration_distinguishes_frontend_default_and_console_checkbox(body, expected):
    assert registration_options(body)["usageLogEnabled"] is expected


def test_video_usage_uses_requested_tenant_and_pins_retry_settings():
    body = {"db_name": "customer_db", "chatbotid": "customer-bot", "mb_id": "customer-member"}
    source = {"usageJobId": "console-scenario", "usageMemberId": "console-member",
              "workSettings": {"db_name": "aniestkh", "chatbotid": "console-bot"}}
    options = {}
    asyncio.run(prepare_video_usage(
        None, options, body, source=source, previous_job=None, settings=source["workSettings"],
        metadata=body, request_id="customer-request",
    ))
    assert options["usageDbName"] == "customer_db"
    assert options["usageMemberId"] == "customer-member"
    assert options.get("usageJobId") != "console-scenario"
    assert options["usageLogEnabled"] is True
    retried = {}
    asyncio.run(prepare_video_usage(
        None, retried, {**body, "usageLogEnabled": False}, source=source,
        previous_job={"options": options}, settings=source["workSettings"],
        metadata=body, request_id="retry-request",
    ))
    assert retried["usageDbName"] == "customer_db"
    assert retried["usageRequestId"] == "customer-request"
    assert retried["usageLogEnabled"] is True


@pytest.mark.parametrize("flags, registers", [
    ({}, True),
    ({"usageLogEnabled": False}, False),
    ({"usageLogEnabled": True}, True),
    ({"usageLogOverride": False}, False),
])
def test_dev_user_scenario_registration_honors_explicit_opt_out(tmp_path, flags, registers):
    config = dict.fromkeys(('MARIA_DB_HOST', 'MARIA_DB_PORT', 'MARIA_DB_USER', 'MARIA_DB_PASSWORD'), 'test')
    delivery = UsageDatabase(config, tmp_path / 'scenario-outbox.sqlite3')
    service = SimpleNamespace(config=config, usage_database=delivery)
    usage = asyncio.run(begin_scenario_usage(
        service, {'db_name': 'dev_user', 'chatbotid': 'bot', 'mb_id': 'member', **flags},
        job_id='scenario-job', session_id='scenario-session', request_id='scenario-request',
    ))
    usage.capture({'provider': 'gemma', 'model': 'test-model', 'total_tokens': 31, 'call_status': 'completed'})
    usage.finish('completed')

    rows = delivery.pending()
    assert len(rows) == int(registers)
    if registers:
        row = rows[0]
        assert row['database'] == 'dev_user'
        assert row['table'] == 'AIPRO_API_USAGE_LOG'
        assert row['data']['job_type'] == 'shortform_scenario'
        assert row['data']['total_tokens'] == 31


@pytest.mark.parametrize('inherited', [False, True])
@pytest.mark.parametrize('flags, registers', [
    ({}, True),
    ({'usageLogEnabled': False}, False),
    ({'usageLogEnabled': True}, True),
    ({'usageLogOverride': False}, False),
])
def test_dev_user_previs_registers_usage_with_direct_or_inherited_database(tmp_path, inherited, flags, registers):
    from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_registration import record_previs_usage

    config = dict.fromkeys(('MARIA_DB_HOST', 'MARIA_DB_PORT', 'MARIA_DB_USER', 'MARIA_DB_PASSWORD'), 'test')
    delivery = UsageDatabase(config, tmp_path / 'previs-outbox.sqlite3')
    service = SimpleNamespace(config=config, usage_database=delivery)
    settings = {'db_name': 'dev_user', 'chatbotid': 'bot', 'mb_id': 'member'}
    scenario = {'settings': settings, 'usageJobId': 'scenario-job'} if inherited else None
    metadata = {} if inherited else settings
    job = {'chatModel': 'test-model'}
    asyncio.run(prepare_previs_usage(
        service, job, {**metadata, **flags}, scenario=scenario, metadata=metadata, request_id='previs-request',
    ))
    snapshot = {
        'state': 'completed', 'data': job,
        'events': [{'type': 'ai_usage', 'value': {
            'provider': 'gemma', 'model': 'test-model', 'total_tokens': 41, 'call_status': 'completed',
        }}],
    }
    service.store = {'previs-job': snapshot}
    record_previs_usage(service, 'previs-job')

    rows = delivery.pending()
    assert len(rows) == int(registers)
    if registers:
        row = rows[0]
        assert row['database'] == 'dev_user'
        assert row['table'] == 'AIPRO_API_USAGE_LOG'
        assert row['data']['job_type'] == 'shortform_previs'
        assert row['data']['job_id'] == ('scenario-job' if inherited else 'previs-job')
        assert row['data']['total_tokens'] == 41


@pytest.mark.parametrize('fallback', [False, True])
def test_video_database_rows_use_final_provider_and_completed_result(tmp_path, fallback):
    job_id = '92e6c430-c208-43a1-9053-b9d54938a578'
    config = dict.fromkeys(('MARIA_DB_HOST', 'MARIA_DB_PORT', 'MARIA_DB_USER', 'MARIA_DB_PASSWORD'), 'test')
    delivery = UsageDatabase(config, tmp_path / 'outbox.sqlite3')
    store = VideoJobs(tmp_path / 'videos.sqlite3')
    initial = {'provider': 'replicate_video', 'model': 'minimax/h3', 'region': 'global', 'resolution': '768P'}
    wan = {'provider': 'wan', 'model': 'wan3.0-video', 'region': 'singapore', 'resolution': '720P'}
    expected_model = 'wan3.0-video' if fallback else 'minimax/h3'
    expected_provider = 'dashscope' if fallback else 'replicate_video'
    metadata = {
        'completedAt': 1797387641.0,
        'ai_usage': [
            {'id': 'failed-h3', 'provider': 'replicate_video', 'model': 'minimax/h3',
             'modality': 'video', 'billing_unit': 'second', 'call_status': 'failed',
             'provider_request_id': 'failed-provider-task'},
            {'id': 'final-video', 'provider': expected_provider, 'model': expected_model,
             'modality': 'video', 'billing_unit': 'second', 'call_status': 'succeeded',
             'provider_request_id': 'final-provider-task', 'duration_seconds': 15},
            {'id': 'image', 'provider': 'openai', 'model': 'gpt-image-2',
             'modality': 'image', 'call_status': 'completed', 'total_tokens': 29},
        ],
    }
    if fallback:
        metadata['videoModelFallback'] = {'options': wan}
    store.create(job_id, {'jobId': 'source'}, {
        **initial, 'usageLogEnabled': True, 'usageDbName': 'customer_db',
        'workSettings': {'chatbotid': 'bot'}, 'duration': 15,
    }, initial_metadata=metadata)
    store.update(job_id, state='completed')
    service = SimpleNamespace(usage_database=delivery, usage_history={})
    record_video_usage(SimpleNamespace(store=store, service=service), job_id)

    rows = delivery.pending()
    model_rows = [row['data'] for row in rows if row['table'] == 'AIPRO_API_USAGE_LOG'
                  and row['data']['modality'] == 'video']
    assert len(model_rows) == 1
    usage = model_rows[0]
    assert usage['provider'] == expected_provider and usage['model'] == expected_model
    assert usage['duration_seconds'] == 15
    completion = next(row['data'] for row in rows if row['table'] == 'chatbot_video_create_log')
    assert completion['video_model'] == ('wan-3.0' if fallback else 'hailuo-03')
    assert completion['resolution'] == ('720P' if fallback else '768P')
    assert completion['token'] == '29'
    assert completion['create_video'] == ''
    raw = json.loads(usage['raw_usage'])
    assert raw['provider_request_id'] == 'final-provider-task'
    assert 'provider_request_ids' not in raw
    assert 'video' not in raw.get('output_files', {})


def test_production_history_reuses_root_with_usage_disabled_and_keeps_output_ids(tmp_path):
    from uuid import uuid4

    from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_history import UsageHistory

    root_id, first_id, revision_id, video_one, video_two, foreign_video = [str(uuid4()) for _ in range(6)]
    settings = {'db_name': 'dev_user', 'chatbotid': str(uuid4())}
    history = UsageHistory(tmp_path / 'history.sqlite3')
    scenarios = ScenarioSessions(tmp_path / 'scenarios')
    database = UsageDatabase({}, tmp_path / 'outbox.sqlite3')
    jobs = VideoJobs(tmp_path / 'videos.sqlite3')
    service = SimpleNamespace(root=tmp_path, usage_database=database, usage_history=history,
                              scenarios=scenarios, archive=MediaArchive(tmp_path),
                              store=SimpleNamespace(history_snapshot=lambda: ([], [])), config={})
    manager = SimpleNamespace(store=jobs)
    scenario = {'job_id': root_id, 'title': 'Example', 'scenes': [], 'settings': settings}
    scenarios.save(scenario, session_id=root_id)
    assert history.production_details(root_id, service, manager)['scenario']['title'] == 'Example'

    first = {'id': first_id, 'chatModel': 'gemma', 'scenarioSessionId': root_id, 'version': 1}
    revision = {'id': revision_id, 'chatModel': 'gemma', 'scenarioSessionId': root_id, 'version': 2}
    metadata = {**settings, 'usageLogEnabled': False}
    asyncio.run(prepare_previs_usage(service, first, metadata, scenario=scenario, metadata=settings, request_id='r1'))
    asyncio.run(prepare_previs_usage(service, revision, metadata, scenario=None, metadata=settings, request_id='r2',
                                    revision=first))
    assert first['productionJobId'] == revision['productionJobId'] == root_id
    assert not first['usageLogEnabled'] and not revision['usageLogEnabled']
    for job in (first, revision):
        history.save_previs(job, 'completed')
        history.record_usage(job['id'], {'id': str(uuid4()), 'total_tokens': 10})
    history.record_usage(root_id, {'id': str(uuid4()), 'job_type': 'shortform_scenario', 'total_tokens': 20})

    async def create_video(execution_id, parent, identity, provider, model):
        source = {'jobId': parent['id'], 'mediaIndex': 0}
        body = {**identity, 'requestId': execution_id, 'source': source, 'usageLogEnabled': False}
        options = {'provider': provider, 'model': model, 'workSettings': identity}
        await prepare_video_usage(service, options, body, source=parent, previous_job=None, settings=identity,
                                  metadata=identity, request_id='video-http-request')
        jobs.create(execution_id, source, options)
        jobs.update(execution_id, state='completed',
                    metadata={'ai_usage': [{'id': str(uuid4()), 'total_tokens': 30}]})
        return options

    one = asyncio.run(create_video(video_one, first, settings, 'replicate_video', 'minimax/h3'))
    two = asyncio.run(create_video(video_two, revision, settings, 'wan', 'wan3.0-video'))
    foreign = asyncio.run(create_video(foreign_video, revision, {**settings, 'db_name': 'aniestkh'},
                                       'wan', 'wan3.0-video'))
    assert one['productionJobId'] == two['productionJobId'] == root_id
    assert foreign['productionJobId'] == foreign_video
    database.enqueue(f'video-create:{video_one}', 'dev_user', 'chatbot_video_create_log', {}, True)
    from ai_video.video_higgsfield_jutsu.python_backend.usage.video_create_log_delivery import _video_log_receipt
    _video_log_receipt(database._db, f'video-create:{video_one}', 42)

    result = history.production_details(root_id, service, manager, tenant='dev_user')
    assert result['job_id'] == root_id
    assert result['scenario']['totalTokens'] == 20
    assert [row['jobId'] for row in result['previs']] == [first_id, revision_id]
    assert [row['id'] for row in result['videos']] == [video_one, video_two]
    assert result['videos'][0]['completionLog']['logId'] == 42
    assert result['totalTokens'] == 100
    assert history.production_details(root_id, service, manager, tenant='aniestkh') is None
    assert history.details(first_id, service, manager)['videos'][0]['job_id'] == video_one
