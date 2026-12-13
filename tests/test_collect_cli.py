import asyncio
import json
from pathlib import Path

import httpx
import pandas
import pytest
from economy import FakeModels
from typer.testing import CliRunner, Result

from economy_flow_rag import cli, market_providers
from economy_flow_rag.database import migrate

ROOT = Path(__file__).parents[1]
SHIPPED = json.loads((ROOT / "data/sources.json").read_text())
KEYS = ("DART_API_KEY", "ECOS_API_KEY", "FRED_API_KEY", "DATA_GO_KR_API_KEY", "SEC_USER_AGENT")


class Models(FakeModels):
    def __init__(self, settings: object) -> None:
        super().__init__()

    async def aclose(self) -> None:
        return None


@pytest.fixture
async def seen(empty_schema: str, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    await migrate(empty_schema)
    requests: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=b"not json", headers={"content-type": "text/html"})

    monkeypatch.setenv("DATABASE_URL", empty_schema)
    for key in KEYS:
        monkeypatch.setenv(key, "")
    monkeypatch.setattr(cli, "LocalInference", Models)
    monkeypatch.setattr(
        cli,
        "collection_client",
        lambda settings: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    return requests


async def invoke(*arguments: str) -> Result:
    return await asyncio.to_thread(CliRunner().invoke, cli.app, list(arguments))


async def test_shipped_config_without_keys_reaches_only_the_keyless_reviewed_sources(
    seen: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    symbols: list[str] = []

    def download(symbol: str, start: object, end: object) -> pandas.DataFrame:
        symbols.append(symbol)
        return pandas.DataFrame()

    monkeypatch.setattr(market_providers, "_download_yfinance", download)
    result = await invoke("collect", "--config", str(ROOT / "data/sources.json"))
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout[result.stdout.index("{") :])
    assert report["summary"] == {"success": 1, "failed": 0, "skip": 8}
    assert {item["reason"] for item in report["sources"]} == {
        None,
        "missing_key",
        "missing_user_agent",
        "no_new_data",
        "policy_unverified",
    }
    assert {url.split("/")[2] for url in seen} == {"www.federalreserve.gov"}
    assert symbols == ["^GSPC"]


async def test_failed_source_exits_one_and_others_still_run(
    seen: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DART_API_KEY", "k")
    config = {**SHIPPED, "prices": [], "brokers": []}
    config["dart"] = {**config["dart"], "policy": {**config["dart"]["policy"], "terms": "allowed"}}
    path = tmp_path / "sources.json"
    path.write_text(json.dumps(config))
    result = await invoke("collect", "--config", str(path))
    assert result.exit_code == 1, result.output
    report = json.loads(result.stdout[result.stdout.index("{") :])
    assert report["sources"][0]["status"] == "failed"
    assert len(report["sources"]) == 6


async def test_bad_configuration_and_smoke_arguments_exit_two(
    seen: list[str], tmp_path: Path
) -> None:
    config = json.loads(json.dumps(SHIPPED))
    config["edgar"]["policy"]["allowed_hosts"] = ["x.com"]
    path = tmp_path / "sources.json"
    path.write_text(json.dumps(config))
    for arguments in (
        ("collect", "--config", str(path)),
        ("collect", "--config", str(ROOT / "data/sources.json"), "--source", "nope"),
        ("collect", "--config", str(ROOT / "data/sources.json"), "--smoke"),
    ):
        assert (await invoke(*arguments)).exit_code == 2
    assert seen == []


async def test_collect_link_requires_reviewed_terms_and_refuses_private_urls(
    seen: list[str], tmp_path: Path
) -> None:
    metadata = tmp_path / "metadata.json"
    metadata.write_text(json.dumps({"publisher": "p", "instruments": []}))
    arguments = ("collect-link", "https://127.0.0.1/a", "--metadata", str(metadata))
    assert (await invoke(*arguments)).exit_code == 2
    metadata.write_text(json.dumps({"publisher": "p", "instruments": [], "terms_reviewed": True}))
    refused = await invoke(*arguments)
    assert refused.exit_code == 2 and "public address" in refused.output
    assert seen == []
