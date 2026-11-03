"""Review reproductions against a663af5. Uses only temporary data and loopback.

No model inference, production config writes or real media access. Observations
capture defects; this is evidence for DSH's repair tests, not a passing product
acceptance suite. Run from repository root with python -B -X utf8 <this file>.
"""
import asyncio
import copy
import hashlib
import ipaddress
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app import config, models
from app.database import init_db
from app.services import coverage, axle
from app.services.ffmpeg_utils import plan_chunks
from app.services.llm_schema import index_segments, validate_points
from app.services.policy import InferencePolicy
from app.workers import task_runner
from tests.support import Workspace, LocalOpenAIServer

OBSERVATIONS = []
REAL_CONNECT = socket.socket.connect


def guarded_connect(sock, address):
    if isinstance(address, tuple):
        try:
            local = ipaddress.ip_address(address[0]).is_loopback
        except ValueError:
            local = str(address[0]).lower() == 'localhost'
        if not local:
            raise RuntimeError('Review disallows non-loopback connections')
    return REAL_CONNECT(sock, address)


socket.socket.connect = guarded_connect


def record(name, **details):
    OBSERVATIONS.append({'name': name, **details})


def main():
    real_cfg = ROOT / 'config.local.yaml'
    before = hashlib.sha256(real_cfg.read_bytes()).hexdigest()
    ws = Workspace().activate()
    try:
        ws.write_config()
        cfg = config.load_config()
        init_db(ws.db_path)

        # Exact production shape: combine() -> _finalize_status().
        llm_cov = coverage.build_llm_coverage(
            [{'start': 0, 'end': 50}, {'start': 50, 'end': 100}],
            [{'start': 50, 'end': 100, 'error': 'simulated_failure'}], 100)
        combined = coverage.combine({'llm': llm_cov})
        task = models.create_task(str(ws.root / 'fake.mp4'), None, 0, duration=100)
        status = task_runner._finalize_status(task['id'], combined, 1)
        record('combined_partial_becomes_done', llm_coverage=llm_cov,
               combined_partial=combined['partial'], saved_status=status,
               saved_message=models.get_task(task['id'])['message'])
        assert combined['partial'] and status == 'done' and llm_cov['ratio'] == 1

        asr_cov = coverage.build_asr_coverage(plan_chunks(20, 10), {}, 20)
        record('manifest_src_coordinates_not_read_by_coverage', coverage=asr_cov)
        assert asr_cov['ok'] == 2 and asr_cov['ratio'] == 0

        # Valid JSON with an invalid task schema is counted as successful analysis.
        class InvalidClient:
            concurrency = 1
            async def analyze_document(self, *args, **kwargs):
                return {'unexpected': 'no points array'}
        sentences = index_segments([{'start': 0, 'end': 10, 'text': 'actual source'}])
        points, cov, warnings = asyncio.run(axle.find_points(
            InvalidClient(), sentences, SimpleNamespace(window_seconds=600,
            overlap_seconds=60, prompt_token_budget=6000), gpu_serial=False))
        record('invalid_schema_reports_full_coverage', points=points,
               coverage=cov, warnings=warnings)
        assert warnings and not points and cov['ok'] == 1 and cov['ratio'] == 1

        # A block only contains sentence 1, but the global index authorizes sentence 3.
        indexed = index_segments([{'start':0,'end':10,'text':'source one'},
            {'start':100,'end':110,'text':'source two'},
            {'start':900,'end':910,'text':'source three'}])
        accepted, warnings = validate_points({'points':[{
            'start_id':1.9,'end_id':3.2,'score':8,'title':'t',
            'reason':'"FABRICATED QUOTE" [999]'}]}, window_start=0,
            window_end=10,media_start=0,media_end=1000,
            id_index={s['id']:s for s in indexed})
        record('cross_window_fractional_ids_and_unverified_quote',
               accepted=accepted, warnings=warnings)
        assert accepted and accepted[0]['end'] == 910 and not warnings

        invalid_cfg = copy.deepcopy(cfg)
        invalid_cfg.inference.mode = 'strict_lcoal'
        policy = InferencePolicy(invalid_cfg)
        policy.check_url('https://example.invalid/v1')  # Parsing only, never connects.
        record('unknown_policy_mode_fails_open', mode=policy.mode,
               strict=policy.strict, remote_url_passed=True)
        assert not policy.strict

        # Configuration test has its own credential path, ignoring auth_mode=none.
        from app.api.config import test_connection, TestConnectionPayload
        from app.services.ai_client import AIClient
        with LocalOpenAIServer() as server:
            ws.write_config({'ai': {'base_url': server.base_url,
                'api_key': 'REVIEW_FAKE_SENTINEL', 'auth_mode': 'none',
                'llm_model': 'configured-model-not-first-in-list'}})
            async def auth_case():
                client = AIClient(config.load_config())
                normal_auth = client.endpoints['llm'].target.send_auth
                await client.close()
                result = await test_connection(TestConnectionPayload(
                    kind='global', base_url=server.base_url, deep=True))
                return normal_auth, result
            normal_auth, result = asyncio.run(auth_case())
            record('connection_test_ignores_auth_and_selected_model',
                   normal_send_auth=normal_auth,
                   connection_test_auth_sent=result['auth_sent'],
                   server_observed_auth=any('authorization' in r['headers'] for r in server.requests),
                   selected_model='configured-model-not-first-in-list',
                   tested_model=result.get('deep',{}).get('model'),
                   deep_ok=result.get('deep',{}).get('ok'))
            assert not normal_auth and result['auth_sent']
            assert result['deep']['model'] != 'configured-model-not-first-in-list'

        # Reaxle validation accepts only-one-field changes without merging config.
        from app.api.axles import reaxle_task, ReaxlePayload
        ws.write_config()
        models.update_task(task['id'], status='done')
        with patch.object(task_runner, 'start_reaxle', return_value=True):
            response = asyncio.run(reaxle_task(task['id'], ReaxlePayload(
                target_min_seconds=99999)))
        record('reaxle_accepts_inconsistent_partial_override',
               response=response, requested_min=99999,
               configured_max=config.load_config().axle.target_max_seconds)
        assert response['ok']

        settings=SimpleNamespace(target_min_seconds=30,target_max_seconds=60,
            hard_max_seconds=120,merge_gap_seconds=0,min_axle_seconds=20,max_axles=100)
        output = axle.merge_points([{'start':0,'end':125,'title':'t','reason':'r','score':8}],
                                  settings, [{'start':65},{'start':125}])
        record('sentence_alignment_exceeds_target_max',
               intervals=[[p['start'],p['end']] for p in output])
        assert any(p['end']-p['start']>60 for p in output)

        # The exporter writes *.part.mp4, but the listing includes every *.mp4.
        from app.api.export import list_exports
        export_dir = Path(config.load_config().data.tasks_dir) / task['id'] / 'exports'
        export_dir.mkdir(parents=True)
        (export_dir / 'clip_001_0.00s_2.00s_job.part.mp4').write_bytes(b'incomplete')
        listing = asyncio.run(list_exports(task['id']))
        record('unfinished_export_listed_as_success', files=listing)
        assert listing[0]['status'] == 'ok' and '.part.mp4' in listing[0]['filename']
    finally:
        ws.cleanup()
    after = hashlib.sha256(real_cfg.read_bytes()).hexdigest()
    assert before == after
    report={'head':'a663af5','production_config_unchanged':True,
            'scope':'isolated deterministic behavior; no real models or cloud requests',
            'observations':OBSERVATIONS}
    out=Path(__file__).with_name('dsh-review-2026-11-03-repro.json')
    out.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
