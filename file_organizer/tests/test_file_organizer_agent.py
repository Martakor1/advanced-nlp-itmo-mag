"""Check owned components, explicit initialization and CLI without external accounts."""

import argparse
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr, ValidationError

from file_organizer.adapter.cli import main as cli
from file_organizer.adapter.llm.openai_model_adapter import OpenAIModelAdapter
from file_organizer.adapter.tool.elastic_backend.elastic_mcp import MCPConnectionError
from file_organizer.core.config import LAB_DIR, Settings
from file_organizer.core.file_organizer_agent import FileOrganizerAgent


async def test_mcp_outage_allows_files_and_reconnect(tmp_path, monkeypatch):
    discover = AsyncMock(side_effect=MCPConnectionError("offline"))
    monkeypatch.setattr(
        "file_organizer.core.file_organizer_agent.ElasticsearchMCPAdapter.discover_tools", discover
    )
    agent = FileOrganizerAgent(
        Settings(
            workspace_root=tmp_path,
            elasticsearch_enabled=True,
            openai_api_key=SecretStr("offline-key"),
        )
    )
    await agent.initialize()
    assert len(agent.tools) == 11 and agent.mcp_error == "offline"
    thread = agent.session.session_id
    memory = agent.conversation._memory
    discover.side_effect = None
    discover.return_value = [agent.local_tools[0]]
    await agent.reconnect_elastic()
    assert agent.mcp_error is None and len(agent.tools) == 14
    assert agent.session.session_id == thread and agent.conversation._memory is memory


async def test_disabled_agent_never_connects_to_mcp(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Disabled Elasticsearch must not initialize MCP")

    monkeypatch.setattr(
        "file_organizer.core.file_organizer_agent.ElasticsearchMCPAdapter", forbidden
    )
    agent = FileOrganizerAgent(Settings(workspace_root=tmp_path, elasticsearch_enabled=False))
    await agent.initialize(with_conversation=False)
    assert len(agent.tools) == 11
    assert agent.file_system_backend is not None and agent.web is not None
    assert agent.toolkit is not None
    assert agent.local_tools[:-3] == [*agent.toolkit.tools, agent.web.tool]
    assert agent.elastic is None and agent.conversation is None


@pytest.mark.parametrize(
    ("enabled", "flags", "expected_disabled"),
    [
        (False, [], True),
        (True, [], False),
        (False, ["--with-elastic"], False),
        (True, ["--without-elastic"], True),
    ],
)
def test_cli_elastic_flags_override_environment(enabled, flags, expected_disabled, monkeypatch):
    monkeypatch.setattr(cli.Settings, "from_env", lambda _: Settings(elasticsearch_enabled=enabled))
    observed = []

    async def initialize(agent, *, with_conversation):
        observed.append(not agent.elastic_enabled)
        assert not with_conversation

    monkeypatch.setattr(FileOrganizerAgent, "initialize", initialize)
    monkeypatch.setattr(sys, "argv", ["file-organizer", "--check", *flags])
    assert cli.main() == 0
    assert observed == [expected_disabled]


async def test_agent_discovers_mcp_and_reuses_components_when_starting_chat(tmp_path):
    settings = Settings(
        workspace_root=tmp_path,
        elasticsearch_enabled=True,
        mcp_transport="stdio",
        mcp_server_command=sys.executable,
        mcp_server_args=[str(Path(__file__).parent / "fixtures" / "mcp_server.py")],
        mcp_discovery_timeout_seconds=30,
        openai_api_key=SecretStr("offline-test-key"),
    )
    agent = FileOrganizerAgent(settings)
    await agent.initialize(with_conversation=False)
    assert {tool.name for tool in agent.tools} == {
        "cat",
        "head",
        "tail",
        "grep",
        "ls",
        "write",
        "move",
        "web_fetch",
        "generate_document_id_tool",
        "make_excerpt",
        "load_skill",
        "elastic_upsert_excerpts",
        "elastic_search_excerpts",
        "elastic_sync_document_path",
    }
    assert (tmp_path / "input").is_dir() and (tmp_path / "data").is_dir()
    for tool in agent.tools:
        assert tool.description and tool.args_schema

    # Construct the real provider and agent with fake credentials, without invoking LLM.
    original_tools = agent.tools
    original_elastic = agent.elastic
    await agent.initialize()
    session = agent.session
    assert agent.llm is not None and agent.conversation is not None
    original_llm = agent.llm
    assert session is not None
    await agent.initialize()
    assert agent.tools is original_tools and agent.elastic is original_elastic
    assert agent.session is session
    assert agent.llm is original_llm
    await agent.reset()


async def test_check_without_elastic_needs_no_key_or_llm(tmp_path, monkeypatch, capsys):
    settings = Settings(workspace_root=tmp_path)
    monkeypatch.setattr(cli.Settings, "from_env", lambda _: settings)

    def forbidden(*args, **kwargs):
        raise AssertionError("--check must not initialize an LLM")

    monkeypatch.setattr(OpenAIModelAdapter, "create_model", forbidden)
    assert await cli.run(argparse.Namespace(env_file=None, check=True, without_elastic=True)) == 0
    output = capsys.readouterr().out
    assert "cat, head, tail, grep, ls, write, move, web_fetch" in output
    assert "Запросов к LLM не было" in output


async def test_normal_cli_requires_key_before_connecting_mcp(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.Settings, "from_env", lambda _: Settings(workspace_root=tmp_path))

    async def forbidden(*args, **kwargs):
        raise AssertionError("Missing LLM key must be reported before a network connection")

    monkeypatch.setattr(FileOrganizerAgent, "_initialize_local_tools", forbidden)
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        await cli.run(argparse.Namespace(env_file=None, check=False, without_elastic=False))


def test_shell_env_wins_and_workspace_is_independent_of_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_MODEL", "shell-model")
    monkeypatch.setenv("WORKSPACE_ROOT", "workspace")
    dotenv = tmp_path / "test.env"
    dotenv.write_text("LLM_MODEL=dotenv-model\n", encoding="utf-8")
    settings = Settings.from_env(dotenv)
    assert settings.llm_model == "shell-model"
    assert settings.workspace_root == LAB_DIR / "workspace"


def test_invalid_config_error_output_does_not_expose_secret(monkeypatch, capsys):
    def invalid(_):
        raise ValidationError.from_exception_data(
            "Settings",
            [
                {
                    "type": "float_parsing",
                    "loc": ("llm_timeout_seconds",),
                    "input": "secret-not-a-number",
                }
            ],
        )

    monkeypatch.setattr(cli.Settings, "from_env", invalid)
    monkeypatch.setattr(sys, "argv", ["file-organizer", "--check"])
    assert cli.main() == 2
    output = capsys.readouterr().out
    assert "llm_timeout_seconds" in output
    assert "secret-not-a-number" not in output


def test_provider_parameters_are_compatible_with_locked_dependencies():
    adapter = OpenAIModelAdapter(Settings(openai_api_key=SecretStr("offline-test-key")))
    assert adapter.model is None
    model = adapter.create_model()
    assert adapter.create_model() is model
    assert model.model_name == "gpt-4.1-mini"
    assert model.request_timeout == 60
    assert model.max_retries == 0
    assert model.max_tokens == 4096


async def test_agent_rejects_external_input_symlink(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (workspace / "input").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Creating directory symlinks requires Windows developer mode or privilege")
    with pytest.raises(ValueError, match="input"):
        await FileOrganizerAgent(Settings(workspace_root=workspace)).initialize(
            with_conversation=False
        )
    assert not (workspace / "data").exists()


async def test_constructor_has_no_io_and_chat_requires_initialization(tmp_path):
    workspace = tmp_path / "not-created"
    agent = FileOrganizerAgent(Settings(workspace_root=workspace))
    assert not workspace.exists()
    assert agent.file_system_backend is None and agent.web is None and agent.tools == []
    with pytest.raises(RuntimeError, match="initialize"):
        await agent.ask("hello")
    with pytest.raises(RuntimeError, match="initialize"):
        await agent.reset()
    assert not workspace.exists()
