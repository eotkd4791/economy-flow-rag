#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
exec uv run python - "$@" <<'PY'
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time

from economy_flow_rag.inference import EMBEDDING_ALIAS, RERANKING_ALIAS, LocalInference
from economy_flow_rag.settings import Settings

parser = argparse.ArgumentParser(description="Serve existing QMD models without changing QMD")
parser.add_argument("command", choices=["start", "stop", "status", "probe", "check", "--check"])
parser.add_argument("--host", default="127.0.0.1")
args = parser.parse_args(["check" if value == "--check" else value for value in sys.argv[1:]])
settings = Settings()
root = Path.cwd() / ".runtime" / "local-models"
cache = Path(os.environ.get("QMD_MODEL_DIR", str(Path.home() / ".cache/qmd/models")))
models = [
    ("embedding", 8091, cache / "hf_ggml-org_embeddinggemma-300M-Q8_0.gguf", "f470220f84b6235197541352d22f10bf00098a8242c18eaacea9c8a4add557bc", EMBEDDING_ALIAS),
    ("reranking", 8092, cache / "hf_ggml-org_qwen3-reranker-0.6b-q8_0.gguf", "22c9979ce4fbcdc5acdc310c6641c32797eff1aa980b8f7a2db8a8ea23429a48", RERANKING_ALIAS),
]

def identity(pid):
    result = subprocess.run(["ps", "-p", str(pid), "-o", "lstart=", "-o", "command="], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ""

def managed(name):
    path = root / f"{name}.json"
    if not path.exists():
        return None
    record = json.loads(path.read_text())
    current = identity(record["pid"])
    if not current or current != record["identity"]:
        return None
    return record

def verify_files():
    for name, port, path, expected, alias in models:
        if not path.is_file():
            raise RuntimeError(f"Existing {name} GGUF not found: {path}")
        with path.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != expected:
            raise RuntimeError(f"{name} GGUF SHA256 mismatch; refusing to change the indexed model")
    print("GGUF hashes verified; QMD files are read-only")

async def probe():
    inference = LocalInference(settings)
    try:
        if not await inference.health():
            raise RuntimeError("Model endpoints are not ready or model aliases do not match")
        query = await inference.embed_query("삼성전자 메모리 실적 개선 이유")
        docs = ["삼성전자 메모리 사업은 DRAM 가격 상승으로 수익성이 개선되었다.", "오늘 점심은 국수다."]
        vectors = await inference.embed_documents("검색 점검", docs)
        ranking = await inference.rerank("삼성전자 메모리 실적 개선 이유", docs)
        if ranking[0][0] != 0:
            raise RuntimeError("Korean finance relevance probe failed")
        print(json.dumps({"ready": True, "dimensions": [len(query)] + [len(v) for v in vectors], "reranked_indices": [index for index, _ in ranking], "embedding_fingerprint": inference.fingerprint}, ensure_ascii=False))
    finally:
        await inference.aclose()

try:
    if args.command == "start":
        binary = shutil.which("llama-server")
        if not binary:
            raise RuntimeError("Install llama.cpp first: brew install llama.cpp")
        key = settings.local_model_api_key.get_secret_value()
        if args.host not in ("127.0.0.1", "::1", "localhost") and not key:
            raise RuntimeError("Non-loopback bind requires LOCAL_MODEL_API_KEY")
        verify_files()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        root.chmod(0o700)
        keyfile = root / "api-key"
        if any(managed(name) for name, *_ in models):
            old_key = keyfile.read_text().rstrip("\n") if keyfile.exists() else ""
            if old_key != key:
                raise RuntimeError("Stop managed servers before changing LOCAL_MODEL_API_KEY")
        if key:
            descriptor = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "w") as output:
                output.write(key + "\n")
            keyfile.chmod(0o600)
        for name, port, path, expected, alias in models:
            if managed(name):
                print(f"{name}: already managed")
                continue
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                    raise RuntimeError(f"Port {port} is occupied by an unmanaged process; no process was stopped")
            except ConnectionRefusedError:
                pass
            command = [binary, "--model", str(path), "--alias", alias, "--host", args.host, "--port", str(port), "--parallel", "1", "--no-webui", "--cors-origins", "localhost", "--no-cors-credentials"]
            command += (["--embedding", "--pooling", "mean", "--ctx-size", "2048", "--batch-size", "2048", "--ubatch-size", "2048"] if name == "embedding" else ["--reranking", "--ctx-size", "4096", "--batch-size", "4096", "--ubatch-size", "4096"])
            if key:
                command += ["--api-key-file", str(keyfile)]
            child_env = {key: value for key, value in os.environ.items() if key not in {"GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "LOCAL_MODEL_API_KEY", "AUTH_TOKENS"}}
            with (root / f"{name}.log").open("ab") as log:
                process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, env=child_env)
            time.sleep(0.1)
            stamp = identity(process.pid)
            if not stamp:
                raise RuntimeError(f"{name} failed; inspect .runtime/local-models/{name}.log")
            (root / f"{name}.json").write_text(json.dumps({"pid": process.pid, "identity": stamp, "sha256": expected, "alias": alias}))
            print(f"{name}: started pid={process.pid}, port={port}")
        subprocess.run([binary, "--version"], check=True)
        print("Wait for model loading, then run scripts/local-models.sh probe")
    elif args.command == "stop":
        for name, *_ in models:
            record = managed(name)
            if record:
                os.kill(record["pid"], signal.SIGTERM)
                deadline = time.monotonic() + 10
                while identity(record["pid"]) == record["identity"] and time.monotonic() < deadline:
                    time.sleep(0.1)
                if identity(record["pid"]) == record["identity"]:
                    raise RuntimeError(f"{name} did not stop; refusing to delete process metadata")
                (root / f"{name}.json").unlink()
                print(f"{name}: stopped")
            else:
                print(f"{name}: no matching managed process; nothing stopped")
        if not any(managed(name) for name, *_ in models):
            (root / "api-key").unlink(missing_ok=True)
    elif args.command == "status":
        for name, *_ in models:
            record = managed(name)
            print(f"{name}: {'running pid=' + str(record['pid']) if record else 'not managed/running'}")
    else:
        verify_files()
        asyncio.run(probe())
except (RuntimeError, OSError, ValueError) as error:
    print(str(error), file=sys.stderr)
    sys.exit(1)
PY
