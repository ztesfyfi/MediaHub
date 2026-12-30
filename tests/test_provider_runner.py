import hashlib
import json

from fastapi.testclient import TestClient

import provider_runner.main as runner


def test_runner_requires_internal_token(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "TOKEN", "runner-secret")
    monkeypatch.setattr(runner, "ROOT", tmp_path.resolve())
    client = TestClient(runner.app)
    response = client.post("/internal/execute", json={})
    assert response.status_code == 401


def test_runner_rejects_artifact_digest_mismatch(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "TOKEN", "runner-secret")
    monkeypatch.setattr(runner, "ROOT", tmp_path.resolve())
    artifact_dir = tmp_path / "1" / "python" / "1.0.0"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "provider.py").write_text("print('x')", encoding="utf-8")
    client = TestClient(runner.app)
    response = client.post(
        "/internal/execute",
        headers={"X-Runner-Token": "runner-secret"},
        json={
            "source_id": 1,
            "runtime": "python",
            "version": "1.0.0",
            "entry": "provider.py",
            "sha256": "0" * 64,
            "action": "search",
            "params": {"keyword": "test"},
            "timeout_seconds": 5,
        },
    )
    assert response.status_code == 404


def test_runner_executes_only_matching_read_only_artifact(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "TOKEN", "runner-secret")
    monkeypatch.setattr(runner, "ROOT", tmp_path.resolve())
    artifact_dir = tmp_path / "1" / "python" / "1.0.0"
    artifact_dir.mkdir(parents=True)
    entry = artifact_dir / "provider.py"
    entry.write_text(
        "import json,sys\n"
        "req=json.loads(sys.stdin.readline())\n"
        "print(json.dumps({'protocol':'mediahub-provider-v1',"
        "'request_id':req['request_id'],'ok':True,'data':{'items':[{'title':'isolated'}]}}))\n",
        encoding="utf-8",
    )
    digest = hashlib.sha256(entry.read_bytes()).hexdigest()
    client = TestClient(runner.app)
    response = client.post(
        "/internal/execute",
        headers={"X-Runner-Token": "runner-secret"},
        json={
            "source_id": 1,
            "runtime": "python",
            "version": "1.0.0",
            "entry": "provider.py",
            "sha256": digest,
            "action": "search",
            "params": {"keyword": "test"},
            "timeout_seconds": 5,
        },
    )
    assert response.status_code == 200
    assert response.json()["data"]["items"][0]["title"] == "isolated"
