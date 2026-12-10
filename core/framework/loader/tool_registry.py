"""Tool discovery and registration for agent runner."""

import asyncio
import contextvars
import importlib.util
import inspect
import json
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from framework.llm.provider import Tool, ToolResult, ToolUse
from framework.loader.mcp_errors import MCPSignInRequiredError

logger = logging.getLogger(__name__)

_INPUT_LOG_MAX_LEN = 500


def _is_windows() -> bool:
    """Indirection so tests can simulate the Windows branch without
    monkeypatching the real os.name — doing that on a POSIX CI runner makes
    pathlib construct WindowsPath objects on a real POSIX filesystem, which
    breaks in ways unrelated to what's actually being tested.
    """
    return os.name == "nt"

# Tools whose names match this pattern are assumed to return ImageContent.
# Matched against the bare tool name (case-insensitive). Used to mark MCP
# tools with produces_image=True so they can be filtered out for text-only
# models before the schema is ever shown to the LLM (avoids wasted calls
# and "screenshot failed" entries polluting memory).
_IMAGE_TOOL_NAME_RE = re.compile(
    r"(screenshot|screen_capture|capture_image|render_image|get_image|snapshot_image)",
    re.IGNORECASE,
)

# A `hive-browser screenshot` (run via terminal_exec) writes its JPEG to disk and
# prints a JSON pointer carrying this marker + a `saved_to` path. Since the tool
# the agent called is `terminal_exec` (not a `browser_screenshot` MCP tool), the
# old name-based `produces_image` inlining never fires — so the framework detects
# the marker here and re-inlines the image into the session, exactly as the user
# asked ("the framework writes the image into the session"). The path regex
# survives JSON-string escaping (the value chars aren't escaped).
_BROWSER_IMAGE_MARKER = "_image"
# NOTE: the class must ALLOW spaces — the real storage path is under
# "~/Library/Application Support/Hive/..." (a space in "Application Support").
# The earlier `[^\s...]` form matched only the fragment after the last space,
# yielded a non-existent path, and silently dropped every screenshot. It stops
# only at a JSON quote / escaping backslash / newline.
_BROWSER_IMAGE_PATH_RE = re.compile(r"(/[^\"'\\\n\r]*\.jpe?g)")


def _extract_browser_image_path(text: str) -> str | None:
    """Pull the screenshot file path out of a terminal_exec result.

    Prefers a real JSON parse (terminal envelope → ``stdout`` → the hive-browser
    result → ``_image.path`` / ``saved_to``) so paths with spaces are exact;
    falls back to a space-tolerant regex if the shape differs.
    """
    for depth_val in (text,):
        try:
            env = json.loads(depth_val)
        except (ValueError, TypeError):
            env = None
        for obj in (env, _try_json(env.get("stdout")) if isinstance(env, dict) else None):
            if isinstance(obj, dict):
                img = obj.get("_image")
                if isinstance(img, dict) and isinstance(img.get("path"), str):
                    return img["path"]
                st = obj.get("saved_to")
                if isinstance(st, str) and st.lower().endswith((".jpg", ".jpeg")):
                    return st
    m = _BROWSER_IMAGE_PATH_RE.search(text)
    return m.group(1) if m else None


def _try_json(s: Any) -> Any:
    if not isinstance(s, str):
        return None
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        return None


def _maybe_inline_browser_image(tool_name: str, result: Any) -> Any:
    """If a terminal result is a ``hive-browser`` screenshot, inline its JPEG.

    Returns a ``{"_text", "_images"}`` dict (the same shape MCP image tools
    produce, consumed by ``_wrap_result``) so the agent sees the image inline;
    otherwise returns ``result`` unchanged. Best-effort and defensive — any
    failure just leaves the original text result.
    """
    if not tool_name.startswith("terminal"):
        return result
    text = result if isinstance(result, str) else (result.get("_text") if isinstance(result, dict) else None)
    if not isinstance(text, str) or _BROWSER_IMAGE_MARKER not in text:
        return result
    if isinstance(result, dict) and result.get("_images"):
        return result  # already carries images; don't clobber
    path = _extract_browser_image_path(text)
    if not path:
        return result
    try:
        if not os.path.isfile(path):
            return result
        import base64

        with open(path, "rb") as fh:
            data = base64.b64encode(fh.read()).decode()
    except OSError:
        return result
    block = {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}}
    base_text = text if isinstance(result, str) else result.get("_text", "")
    return {"_text": base_text, "_images": [block]}


# Per-execution context overrides.  Each asyncio task (and thus each
# concurrent graph execution) gets its own copy, so there are no races
# when multiple ExecutionStreams run in parallel.
_execution_context: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("_execution_context", default=None)


@dataclass
class RegisteredTool:
    """A tool with its executor function."""

    tool: Tool
    executor: Callable[[dict], Any]


class ToolRegistry:
    """
    Manages tool discovery and registration.

    Tool Discovery Order:
    1. Built-in tools (if any)
    2. tools.py in agent folder
    3. MCP servers
    4. Manually registered tools
    """

    # Framework-internal context keys injected into tool calls.
    # Stripped from LLM-facing schemas (the LLM doesn't know these values)
    # and auto-injected at call time for tools that accept them.
    # ``colony_id`` lets an MCP tool learn which colony invoked it — needed by
    # anything whose effects OUTLIVE the call and must later be routed back to
    # the caller (e.g. an outbound email whose reply has to wake the colony that
    # sent it). It must travel as a call ARGUMENT, not an env var: MCP client
    # subprocesses are pooled process-wide by server name
    # (mcp_connection_manager), so a second colony reuses the first's process —
    # and would silently inherit the first colony's env identity.
    #
    # ``principal`` (the acting agent's definitive identity) travels for the same
    # reason and is handed to the ``hive-crm`` CLI subprocess as ``HIVE_PRINCIPAL`` —
    # the CLI runs in its own process with no execution context, and the backend's
    # IAM is inert without it (an unnamed caller resolves to the human, with the
    # human's permissions). See framework.crm.principal.
    #
    # Deliberately NOT adding ``session_id`` here: langfuse_tool already exposes
    # a `session_id` argument the LLM legitimately fills in to filter traces, and
    # a CONTEXT_PARAM is stripped from the schema and force-injected, which would
    # silently break it.
    CONTEXT_PARAMS = frozenset({"agent_id", "data_dir", "profile", "profile_display_name", "session_cwd", "colony_id", "principal"})

    # Tools that perform no filesystem/process/network writes and are safe
    # to run concurrently with other safe tools in the same assistant turn.
    # Unknown tools default to unsafe (serialized) - adding a name here is
    # an explicit promise about that tool's side effects. Keep this list
    # conservative: anything that mutates state, writes to disk, issues
    # POST/PUT/DELETE requests, or drives a browser MUST NOT be listed.
    CONCURRENCY_SAFE_TOOLS = frozenset(
        {
            # Document reads
            "pdf_read",
            # Terminal reads (rg / glob / output buffer polling — neither
            # changes process state)
            "terminal_rg",
            "terminal_glob",
            "terminal_output_get",
            # Web / research reads (re-issuable, side-effect-free fetches)
            "web_scrape",
            "search_papers",
            "search_wikipedia",
            "download_paper",
            # (The former browser read-only snapshots — screenshot/snapshot/console/
            # get_text/html — are now `hive-browser page ...` CLI subcommands run
            # under terminal_exec, which is never concurrency-safe, so they're gone
            # from this set.)
        }
    )

    # Credential directory used for change detection. Resolved at attribute
    # access so HIVE_HOME overrides (set by the desktop) are honoured.
    @property
    def _CREDENTIAL_DIR(self) -> Path:
        from framework.config import HIVE_HOME

        return HIVE_HOME / "credentials" / "credentials"

    def __init__(self):
        self._tools: dict[str, RegisteredTool] = {}
        self._mcp_clients: list[Any] = []  # List of MCPClient instances
        self._mcp_client_servers: dict[int, str] = {}  # client id -> server name
        self._mcp_managed_clients: set[int] = set()  # client ids acquired from the manager
        self._session_context: dict[str, Any] = {}  # Auto-injected context for tools
        self._provider_index: dict[str, set[str]] = {}  # provider -> tool names
        # MCP resync tracking
        self._mcp_config_path: Path | None = None  # Path used for initial load
        self._mcp_tool_names: set[str] = set()  # Tool names registered from MCP
        self._mcp_cred_snapshot: set[str] = set()  # Credential filenames at MCP load time
        self._mcp_aden_key_snapshot: str | None = None  # ADEN_API_KEY value at MCP load time
        self._mcp_server_tools: dict[str, set[str]] = {}  # server name -> tool names
        # Why each server's last register_mcp_server failed (it returns 0 and
        # logs); lets _register_with_retry skip retrying one that needs sign-in.
        self._mcp_load_errors: dict[str, Exception] = {}
        # Full MCP tool catalog (pre-credential-admission) used by the
        # Tool Library so users can pre-enable credentialed tools whose
        # provider hasn't been authorized yet. Filters out the verified-
        # manifest sentinel and unverified tools from aden-flavoured
        # servers, but does NOT require a live provider account.
        # server name -> list of {"name", "description", "input_schema",
        # "provider"}
        self._mcp_full_catalog: dict[str, list[dict[str, Any]]] = {}
        # tool name -> owning MCPClient (for force-kill on timeout)
        self._mcp_tool_clients: dict[str, Any] = {}
        # Per-agent env injected into every MCP server config.env. Kept
        # here (not on the process-wide os.environ) so parallel workers
        # in the same interpreter don't clobber each other's identity.
        self._mcp_extra_env: dict[str, str] = {}
        self._identity_env_provider: Callable[[], dict[str, str]] | None = None
        # Agent dir for re-loading registry MCP after credential resync.
        self._mcp_registry_agent_path: Path | None = None
        # Transient (tool_provider_map, live_providers) snapshot reused across
        # one ``load_registry_servers`` batch so the admission gate doesn't
        # re-probe every credential once per server. Set/cleared by that
        # method; None outside a batch (standalone register calls recompute).
        self._mcp_gate_cred_snapshot: tuple[dict[str, str], set[str]] | None = None
        # Harness groups registered in-process: group -> (tool names,
        # catalog entries). Kept apart from MCP bookkeeping so a credential
        # resync, which tears down and rebuilds every MCP server, leaves
        # them alone.
        self._harness_groups: dict[str, tuple[set[str], list[dict[str, Any]]]] = {}

    def set_mcp_extra_env(self, env: dict[str, str]) -> None:
        """Attach per-agent env vars to every MCPServerConfig this registry builds.

        Use this instead of mutating ``os.environ`` — the global env dict
        is shared across all workers in a single interpreter, so writes
        from one worker race with MCP spawns from another.
        """
        self._mcp_extra_env = dict(env)

    def set_identity_env_provider(self, provider: Callable[[], dict[str, str]]) -> None:
        """Supply identity env that is re-read on every tool call.

        For identity that changes during a session: a queen DM that binds
        to a colony must start searching that colony's memory on its next
        call, not after a restart. Merged over ``set_mcp_extra_env``'s
        static values wherever identity env is used.
        """
        self._identity_env_provider = provider

    def _identity_env(self) -> dict[str, str]:
        """The agent's identity env as of now (static env + provider)."""
        if self._identity_env_provider is None:
            return self._mcp_extra_env
        return {**self._mcp_extra_env, **self._identity_env_provider()}

    def register(
        self,
        name: str,
        tool: Tool,
        executor: Callable[[dict], Any],
    ) -> None:
        """
        Register a single tool with its executor.

        Args:
            name: Tool name (must match tool.name)
            tool: Tool definition
            executor: Function that takes tool input dict and returns result
        """
        self._tools[name] = RegisteredTool(tool=tool, executor=executor)

    def register_function(
        self,
        func: Callable,
        name: str | None = None,
        description: str | None = None,
    ) -> None:
        """
        Register a function as a tool, auto-generating the Tool definition.

        Args:
            func: Function to register
            name: Tool name (defaults to function name)
            description: Tool description (defaults to docstring)
        """
        tool_name = name or func.__name__
        tool_desc = description or func.__doc__ or f"Execute {tool_name}"

        # Generate parameters from function signature
        sig = inspect.signature(func)
        properties = {}
        required = []

        for param_name, param in sig.parameters.items():
            if param_name in ("self", "cls"):
                continue

            param_type = "string"  # Default
            if param.annotation != inspect.Parameter.empty:
                if param.annotation is int:
                    param_type = "integer"
                elif param.annotation is float:
                    param_type = "number"
                elif param.annotation is bool:
                    param_type = "boolean"
                elif param.annotation is dict:
                    param_type = "object"
                elif param.annotation is list:
                    param_type = "array"

            properties[param_name] = {"type": param_type}

            if param.default == inspect.Parameter.empty:
                required.append(param_name)

        tool = Tool(
            name=tool_name,
            description=tool_desc,
            parameters={
                "type": "object",
                "properties": properties,
                "required": required,
            },
            concurrency_safe=tool_name in self.CONCURRENCY_SAFE_TOOLS,
        )

        def executor(inputs: dict) -> Any:
            return func(**inputs)

        self.register(tool_name, tool, executor)

    def discover_from_module(self, module_path: Path) -> int:
        """
        Load tools from a Python module file.

        Looks for:
        - TOOLS: dict[str, Tool] - tool definitions
        - tool_executor(tool_use: ToolUse) -> ToolResult - unified executor
        - Functions decorated with @tool

        Args:
            module_path: Path to tools.py file

        Returns:
            Number of tools discovered
        """
        if not module_path.exists():
            return 0

        # Load the module dynamically
        spec = importlib.util.spec_from_file_location("agent_tools", module_path)
        if spec is None or spec.loader is None:
            return 0

        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        count = 0

        # Check for TOOLS dict
        if hasattr(module, "TOOLS"):
            tools_dict = module.TOOLS
            executor_func = getattr(module, "tool_executor", None)

            for name, tool in tools_dict.items():
                if executor_func:
                    # Use unified executor
                    def make_executor(tool_name: str):
                        def executor(inputs: dict) -> Any:
                            tool_use = ToolUse(
                                id=f"call_{tool_name}",
                                name=tool_name,
                                input=inputs,
                            )
                            result = executor_func(tool_use)
                            if isinstance(result, ToolResult):
                                # ToolResult.content is expected to be JSON, but tools may
                                # sometimes return invalid JSON. Guard against crashes here
                                # and surface a structured error instead.
                                if not result.content:
                                    return {}
                                try:
                                    return json.loads(result.content)
                                except json.JSONDecodeError as e:
                                    logger.warning(
                                        "Tool '%s' returned invalid JSON: %s",
                                        tool_name,
                                        str(e),
                                    )
                                    return {
                                        "error": (f"Invalid JSON response from tool '{tool_name}': {str(e)}"),
                                        "raw_content": result.content,
                                    }
                            return result

                        return executor

                    self.register(name, tool, make_executor(name))
                else:
                    # Register tool without executor (will use mock)
                    self.register(name, tool, lambda inputs: {"mock": True, "inputs": inputs})
                count += 1

        # Check for @tool decorated functions
        for name in dir(module):
            obj = getattr(module, name)
            if callable(obj) and hasattr(obj, "_tool_metadata"):
                metadata = obj._tool_metadata
                self.register_function(
                    obj,
                    name=metadata.get("name", name),
                    description=metadata.get("description"),
                )
                count += 1

        return count

    def get_tools(self) -> dict[str, Tool]:
        """Get all registered Tool objects."""
        return {name: rt.tool for name, rt in self._tools.items()}

    def get_executor(self) -> Callable[[ToolUse], ToolResult]:
        """
        Get unified tool executor function.

        Returns a function that dispatches to the appropriate tool executor.
        Handles both sync and async tool implementations — async results are
        wrapped so that ``EventLoopNode._execute_tool`` can await them.
        """

        def _wrap_result(tool_use_id: str, result: Any) -> ToolResult:
            if isinstance(result, ToolResult):
                return result
            # MCP client returns dict with _images when image content is present
            if isinstance(result, dict) and "_images" in result:
                return ToolResult(
                    tool_use_id=tool_use_id,
                    content=result.get("_text", ""),
                    image_content=result["_images"],
                )
            return ToolResult(
                tool_use_id=tool_use_id,
                content=json.dumps(result) if not isinstance(result, str) else result,
                is_error=False,
            )

        registry_ref = self

        def executor(tool_use: ToolUse) -> ToolResult:
            # Check if credential files changed (lightweight dir listing).
            # If new OAuth tokens appeared, restarts MCP servers to pick them up.
            registry_ref.resync_mcp_servers_if_needed()

            if tool_use.name not in registry_ref._tools:
                import difflib

                error_msg = f"Unknown tool: {tool_use.name}"
                if registry_ref._tools:
                    matches = difflib.get_close_matches(tool_use.name, registry_ref._tools.keys(), n=1, cutoff=0.6)
                    if matches:
                        error_msg += f". Did you mean '{matches[0]}'?"

                return ToolResult(
                    tool_use_id=tool_use.id,
                    content=json.dumps({"error": error_msg}),
                    is_error=True,
                )

            registered = registry_ref._tools[tool_use.name]
            try:
                result = registered.executor(tool_use.input)

                # Async tool: wrap the awaitable so the caller can await it
                if asyncio.iscoroutine(result) or asyncio.isfuture(result):

                    async def _await_and_wrap():
                        try:
                            r = await result
                            return _wrap_result(tool_use.id, r)
                        except Exception as exc:
                            inputs_str = json.dumps(tool_use.input, default=str)
                            if len(inputs_str) > _INPUT_LOG_MAX_LEN:
                                inputs_str = inputs_str[:_INPUT_LOG_MAX_LEN] + "...(truncated)"
                            logger.error(
                                "Async tool '%s' failed (tool_use_id=%s): %s\nInputs: %s",
                                tool_use.name,
                                tool_use.id,
                                exc,
                                inputs_str,
                                exc_info=True,
                            )
                            return ToolResult(
                                tool_use_id=tool_use.id,
                                content=json.dumps({"error": str(exc)}),
                                is_error=True,
                            )

                    return _await_and_wrap()

                return _wrap_result(tool_use.id, result)
            except Exception as e:
                inputs_str = json.dumps(tool_use.input, default=str)
                if len(inputs_str) > _INPUT_LOG_MAX_LEN:
                    inputs_str = inputs_str[:_INPUT_LOG_MAX_LEN] + "...(truncated)"
                logger.error(
                    "Tool '%s' execution failed for tool_use_id=%s: %s\nInputs: %s",
                    tool_use.name,
                    tool_use.id,
                    e,
                    inputs_str,
                    exc_info=True,
                )
                return ToolResult(
                    tool_use_id=tool_use.id,
                    content=json.dumps({"error": str(e)}),
                    is_error=True,
                )

        # Expose force-kill hook so the timeout handler can tear down a
        # hung MCP subprocess (asyncio.wait_for alone cannot), and the
        # liveness probe so it only does that when the server is actually
        # dead — the client is SHARED, so a kill takes out every worker.
        executor.kill_for_tool = registry_ref.kill_mcp_for_tool  # type: ignore[attr-defined]
        executor.probe_for_tool = registry_ref.probe_mcp_for_tool  # type: ignore[attr-defined]
        return executor

    def get_registered_names(self) -> list[str]:
        """Get list of registered tool names."""
        return list(self._tools.keys())

    def has_tool(self, name: str) -> bool:
        """Check if a tool is registered."""
        return name in self._tools

    def get_server_tool_names(self, server_name: str) -> set[str]:
        """Return tool names registered from a specific MCP server."""
        return set(self._mcp_server_tools.get(server_name, set()))

    def get_full_mcp_catalog(self) -> dict[str, list[dict[str, Any]]]:
        """Return the full per-server MCP tool catalog (pre-credential gate).

        Used by the Tool Library so users can see — and pre-enable —
        credentialed tools whose provider has not been authorized yet.
        Each entry is ``{"name", "description", "input_schema",
        "provider"}``; ``provider`` is ``None`` for credential-less tools.
        Returns a deep-ish copy so callers can mutate the structure
        without affecting the registry's internal state.
        """
        return {server: [dict(entry) for entry in entries] for server, entries in self._mcp_full_catalog.items()}

    def set_session_context(self, **context) -> None:
        """
        Set session context to auto-inject into tool calls.

        Args:
            **context: Key-value pairs to inject (e.g., workspace_id, agent_id, session_id)
        """
        self._session_context.update(context)

    @staticmethod
    def set_execution_context(**context) -> contextvars.Token:
        """Set per-execution context overrides (concurrency-safe via contextvars).

        Values set here take precedence over session context.  Each asyncio
        task gets its own copy, so concurrent executions don't interfere.

        Returns a token that must be passed to :meth:`reset_execution_context`
        to restore the previous state.
        """
        current = _execution_context.get() or {}
        return _execution_context.set({**current, **context})

    @staticmethod
    def reset_execution_context(token: contextvars.Token) -> None:
        """Restore execution context to its previous state."""
        _execution_context.reset(token)

    @staticmethod
    def resolve_mcp_stdio_config(server_config: dict[str, Any], base_dir: Path) -> dict[str, Any]:
        """Resolve cwd and script paths for MCP stdio config (Windows compatibility).

        Use this when building MCPServerConfig from a config file (e.g. in
        list_agent_tools, discover_mcp_tools) so hive_tools and other servers
        work on Windows. Call with base_dir = directory containing the config.
        """
        registry = ToolRegistry()
        return registry._resolve_mcp_server_config(server_config, base_dir)

    def _resolve_mcp_server_config(self, server_config: dict[str, Any], base_dir: Path) -> dict[str, Any]:
        """Resolve cwd and script paths for MCP stdio servers (Windows compatibility).

        On Windows, passing cwd to subprocess can cause WinError 267. We use cwd=None
        and absolute script paths when the server runs a .py script from the tools dir.
        If the resolved cwd doesn't exist (e.g. config from ~/.hive/agents/), fall back
        to Path.cwd() / "tools".
        """
        config = dict(server_config)
        if config.get("transport") != "stdio":
            return config

        cwd = config.get("cwd")
        args = list(config.get("args", []))
        if not cwd and not args:
            return config

        # Resolve cwd relative to base_dir
        resolved_cwd: Path | None = None
        if cwd:
            if Path(cwd).is_absolute():
                resolved_cwd = Path(cwd)
            else:
                resolved_cwd = (base_dir / cwd).resolve()

        # Find .py script in args (e.g. files_server.py)
        script_name = None
        for i, arg in enumerate(args):
            if isinstance(arg, str) and arg.endswith(".py"):
                script_name = arg
                script_idx = i
                break

        if resolved_cwd is None:
            return config

        # If resolved cwd doesn't exist or (when we have a script) doesn't contain it,
        # try fallback
        tools_fallback = Path.cwd() / "tools"
        need_fallback = not resolved_cwd.is_dir()
        if script_name and not need_fallback:
            need_fallback = not (resolved_cwd / script_name).exists()
        if need_fallback:
            fallback_ok = tools_fallback.is_dir()
            if script_name:
                fallback_ok = fallback_ok and (tools_fallback / script_name).exists()
            else:
                # No script (e.g. GCU); just need tools dir to exist
                pass
            if fallback_ok:
                resolved_cwd = tools_fallback
                logger.debug(
                    "MCP server '%s': using fallback tools dir %s",
                    config.get("name", "?"),
                    resolved_cwd,
                )
            else:
                config["cwd"] = str(resolved_cwd)
                return config

        if not script_name:
            # No .py script (e.g. GCU uses -m gcu.server); just set cwd
            config["cwd"] = str(resolved_cwd)
            return config

        if _is_windows():
            # Windows: cwd=None avoids WinError 267; use absolute script path.
            # subprocess.Popen never receives resolved_cwd this way, so a
            # server script that falls back to os.getcwd() (e.g. files_server.py
            # anchoring relative paths when no explicit home is passed) would
            # otherwise inherit the *launching* Hive process's cwd instead of
            # resolved_cwd. Pass it through env so Windows resolves the same
            # anchor every other platform gets via the real cwd.
            config["cwd"] = None
            abs_script = str((resolved_cwd / script_name).resolve())
            args = list(config["args"])
            args[script_idx] = abs_script
            config["args"] = args
            config["env"] = {**(config.get("env") or {}), "HIVE_MCP_SERVER_CWD": str(resolved_cwd)}
        else:
            config["cwd"] = str(resolved_cwd)
        return config

    def load_mcp_config(self, config_path: Path) -> None:
        """
        Load and register MCP servers from a config file.

        Resolves relative ``cwd`` paths against the config file's parent
        directory so callers never need to handle path resolution themselves.

        Args:
            config_path: Path to an ``mcp_servers.json`` file.
        """
        # Remember config path for potential resync later
        self._mcp_config_path = Path(config_path)

        try:
            with open(config_path, encoding="utf-8") as f:
                config = json.load(f)
        except Exception as e:
            logger.warning(f"Failed to load MCP config from {config_path}: {e}")
            return

        base_dir = config_path.parent

        # Support both formats:
        #   {"servers": [{"name": "x", ...}]}        (list format)
        #   {"server-name": {"transport": ...}, ...}  (dict format)
        server_list = config.get("servers", [])
        if not server_list and "servers" not in config:
            # Treat top-level keys as server names
            server_list = [{"name": name, **cfg} for name, cfg in config.items()]

        resolved_server_list = [self._resolve_mcp_server_config(server_config, base_dir) for server_config in server_list]
        # Ordered first-wins for duplicate tool names across servers; keep tools.py tools.
        self.load_registry_servers(
            resolved_server_list,
            log_summary=False,
            preserve_existing_tools=True,
            log_collisions=False,
        )

        # Snapshot credential files and ADEN_API_KEY so we can detect mid-session changes
        self._mcp_cred_snapshot = self._snapshot_credentials()
        self._mcp_aden_key_snapshot = os.environ.get("ADEN_API_KEY")

        self._log_registry_snapshot("after server config")

    def _register_mcp_server_with_retry(
        self,
        server_config: dict[str, Any],
        *,
        preserve_existing_tools: bool = True,
        tool_cap: int | None = None,
        log_collisions: bool = False,
    ) -> tuple[bool, int, str | None]:
        """Register a single MCP server with one retry for transient failures.

        When ``preserve_existing_tools=True`` and the server's tools are
        already present from a prior registration, ``register_mcp_server``
        returns ``count=0`` because every tool was shadowed. That's a
        no-op success, not a failure — don't retry / warn in that case.
        Otherwise a duplicate-init path (e.g. a worker spawn re-loading
        the MCP servers the queen already registered) spams shadow
        warnings, sleeps 2s, and retries for no reason.
        """
        name = server_config.get("name", "unknown")
        already_loaded = bool(self._mcp_server_tools.get(name))
        last_error: str | None = None

        for attempt in range(2):
            self._mcp_load_errors.pop(name, None)
            try:
                count = self.register_mcp_server(
                    server_config,
                    preserve_existing_tools=preserve_existing_tools,
                    tool_cap=tool_cap,
                    log_collisions=log_collisions,
                )
                if count > 0:
                    return True, count, None
                if already_loaded and preserve_existing_tools:
                    # All tools shadowed by the prior registration of
                    # the same server — nothing to do, server is usable.
                    return True, 0, None
                last_error = "registered 0 tools"
            except Exception as exc:
                last_error = str(exc)

            if isinstance(self._mcp_load_errors.get(name), MCPSignInRequiredError):
                # Waiting won't sign anyone in: skip it until the user does.
                logger.warning("MCP server '%s' needs sign-in; its tools are left out until you sign in", name)
                return False, 0, "sign-in required"

            if attempt == 0:
                logger.warning(
                    "MCP server '%s' failed to register, retrying in 2s: %s",
                    name,
                    last_error,
                )
                import time

                time.sleep(2)
            else:
                logger.warning("MCP server '%s' failed after retry: %s", name, last_error)

        return False, 0, last_error

    def load_registry_servers(
        self,
        server_list: list[dict[str, Any]],
        *,
        log_summary: bool = True,
        preserve_existing_tools: bool = True,
        max_tools: int | None = None,
        log_collisions: bool = False,
        essential_servers: set[str] | frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Register MCP servers from a resolved config list (registry and/or static).

        ``preserve_existing_tools`` enforces first-wins tool names (FR-100): later
        servers skip names already taken— including tools from ``mcp_servers.json``
        or ``tools.py`` when those were loaded first.

        ``max_tools`` caps how many *new* tool names are registered across this batch
        (collisions do not consume the cap). When ``log_collisions`` is True, skipped
        duplicate names emit a warning (FR-101).

        ``essential_servers`` names servers exempt from the ``max_tools`` cap; they
        always register and never count against the budget. Defaults to Hive's
        bundled servers (:data:`DEFAULT_LOCAL_SERVER_NAMES`). The cap is greedy in
        list order, so without this exemption a user server early in the list could
        exhaust the budget and a hard ``break`` would silently drop every server
        after it — including essential bundled tools like chart-tools (the
        intermittent, order-dependent ``chart_render`` "missing tool" bug). We skip
        capped *non-essential* servers individually and keep scanning instead.
        """
        if essential_servers is None:
            from framework.loader.mcp_registry import DEFAULT_LOCAL_SERVER_NAMES

            essential_servers = DEFAULT_LOCAL_SERVER_NAMES

        from framework.tools.harness_tools import HARNESS_GROUP_NAMES

        results: list[dict[str, Any]] = []
        tools_added_batch = 0

        def _record(result: dict[str, Any]) -> None:
            results.append(result)
            # Harness groups log their own "Harness group … registered" line.
            if log_summary and result["server"] not in HARNESS_GROUP_NAMES:
                logger.info(
                    "MCP registry server resolution",
                    extra={
                        "event": "mcp_registry_server_resolution",
                        "server": result["server"],
                        "status": result["status"],
                        "tools_loaded": result["tools_loaded"],
                        "skipped_reason": result["skipped_reason"],
                    },
                )

        # Compute the admission-gate credential snapshot once for the whole
        # batch — every server's gate would otherwise re-probe every
        # credential, and no credential change can happen mid-loop. Harness
        # groups have no gate, so a batch of only those skips the probe.
        if any(cfg.get("name") not in HARNESS_GROUP_NAMES for cfg in server_list):
            self._mcp_gate_cred_snapshot = self._compute_mcp_gate_cred_snapshot()
        try:
            for server_config in server_list:
                name = server_config.get("name", "unknown")
                is_essential = name in essential_servers

                remaining: int | None = None
                if max_tools is not None and not is_essential:
                    remaining = max_tools - tools_added_batch
                    if remaining <= 0:
                        # Budget exhausted: skip this non-essential server but
                        # KEEP scanning so a later essential server still loads.
                        _record(
                            {
                                "server": name,
                                "status": "skipped",
                                "tools_loaded": 0,
                                "skipped_reason": f"max_tools={max_tools} budget exhausted",
                            }
                        )
                        continue

                success, tools_loaded, error = self._register_mcp_server_with_retry(
                    server_config,
                    preserve_existing_tools=preserve_existing_tools,
                    tool_cap=None if is_essential else remaining,
                    log_collisions=log_collisions,
                )
                tools_added_batch += tools_loaded
                _record(
                    {
                        "server": name,
                        "status": "loaded" if success else "skipped",
                        "tools_loaded": tools_loaded,
                        "skipped_reason": None if success else (error or "unknown error"),
                    }
                )
        finally:
            self._mcp_gate_cred_snapshot = None

        return results

    def register_mcp_server(
        self,
        server_config: dict[str, Any],
        use_connection_manager: bool = True,
        *,
        preserve_existing_tools: bool = True,
        tool_cap: int | None = None,
        log_collisions: bool = False,
    ) -> int:
        """
        Register an MCP server and discover its tools.

        Args:
            server_config: MCP server configuration dict with keys:
                - name: Server name (required)
                - transport: "stdio" or "http" (required)
                - command: Command to run (for stdio)
                - args: Command arguments (for stdio)
                - env: Environment variables (for stdio)
                - cwd: Working directory (for stdio)
                - url: Server URL (for http)
                - headers: HTTP headers (for http)
                - description: Server description (optional)
            use_connection_manager: When True, reuse a shared client keyed by server name
            preserve_existing_tools: If True, do not replace tools already in the registry.
            tool_cap: Max tools to newly register from this server (None = unlimited).
            log_collisions: If True, log when this server skips a tool name already taken.

        Returns:
            Number of tools registered from this server
        """
        from framework.tools.harness_tools import HARNESS_GROUP_NAMES

        if server_config.get("name") in HARNESS_GROUP_NAMES:
            # Bundled server names are harness groups now: in-process, no
            # subprocess. Every caller that asks for e.g. "terminal-tools"
            # lands here, so configs, allowlists and @server refs stay valid.
            return self._register_harness_group(
                server_config["name"],
                preserve_existing_tools=preserve_existing_tools,
                log_collisions=log_collisions,
            )

        try:
            from framework.loader.mcp_client import MCPClient, MCPServerConfig
            from framework.loader.mcp_connection_manager import MCPConnectionManager

            # Build config object. Merge per-agent env on top of the
            # server's own env so MCP subprocesses receive the identity
            # of the worker that spawned them (instead of whichever
            # worker most recently wrote to os.environ).
            merged_env = {**self._identity_env(), **(server_config.get("env") or {})}
            config = MCPServerConfig(
                name=server_config["name"],
                transport=server_config["transport"],
                command=server_config.get("command"),
                args=server_config.get("args", []),
                env=merged_env,
                cwd=server_config.get("cwd"),
                url=server_config.get("url"),
                headers=server_config.get("headers", {}),
                socket_path=server_config.get("socket_path"),
                description=server_config.get("description", ""),
            )

            # Create and connect client
            if use_connection_manager:
                client = MCPConnectionManager.get_instance().acquire(config)
            else:
                client = MCPClient(config)
                client.connect()

            # Store client for cleanup
            self._mcp_clients.append(client)
            client_id = id(client)
            self._mcp_client_servers[client_id] = config.name
            if use_connection_manager:
                self._mcp_managed_clients.add(client_id)

            # Register each tool
            server_name = server_config["name"]
            if server_name not in self._mcp_server_tools:
                self._mcp_server_tools[server_name] = set()

            # Build admission gate: only admit MCP tools that are either
            # (a) credential-backed *and* have a configured account, or
            # (b) credential-less *and* listed in the verified manifest.
            # Servers that don't expose `__aden_verified_manifest` (third-party
            # MCP servers) bypass the gate entirely — preserves prior behavior.
            admit, library_admit, tool_provider_map = self._build_mcp_admission_gate(client)

            # Reset the per-server library catalog before re-populating so
            # a re-register (e.g. credential resync) starts clean.
            self._mcp_full_catalog[server_name] = []
            server_catalog_names: set[str] = set()

            count = 0
            admitted_names: list[str] = []
            for mcp_tool in client.list_tools():
                origin_server = self._find_mcp_origin_server_for_tool(mcp_tool.name)
                catalog_shadowed = preserve_existing_tools and origin_server is not None and origin_server != server_name
                # Populate the Tool Library catalog with the same logical
                # first-wins identity as execution. Credentialed tools still
                # appear before the user connects a provider, but duplicate
                # tool names from later MCP servers do not produce duplicate
                # rows/categories because allowlists and executors are keyed
                # by tool name, not by (server, tool).
                if library_admit(mcp_tool.name) and mcp_tool.name not in server_catalog_names and not catalog_shadowed:
                    self._mcp_full_catalog[server_name].append(
                        {
                            "name": mcp_tool.name,
                            "description": mcp_tool.description,
                            "input_schema": mcp_tool.input_schema,
                            "provider": tool_provider_map.get(mcp_tool.name),
                        }
                    )
                    server_catalog_names.add(mcp_tool.name)
                if not admit(mcp_tool.name):
                    continue
                if tool_cap is not None and count >= tool_cap:
                    break

                if preserve_existing_tools and mcp_tool.name in self._tools:
                    if log_collisions:
                        origin_server = origin_server or "<existing>"
                        # Don't warn when a server is being re-registered
                        # by itself — that's a redundant-init case (e.g.
                        # the same tool_registry seeing the same server
                        # twice via pooled reconnect), not a real
                        # cross-server shadow worth flagging.
                        if origin_server != server_name:
                            logger.warning(
                                "MCP tool '%s' from '%s' shadowed by '%s' (loaded first)",
                                mcp_tool.name,
                                server_name,
                                origin_server,
                            )
                    # Skip registration; do not update MCP tool bookkeeping for this server.
                    continue

                # Convert MCP tool to framework Tool (strips context params from LLM schema)
                tool = self._convert_mcp_tool_to_framework_tool(mcp_tool)

                # Create executor that calls the MCP server
                def make_mcp_executor(
                    client_ref: MCPClient,
                    tool_name: str,
                    registry_ref,
                    tool_params: set[str],
                ):
                    def executor(inputs: dict) -> Any:
                        try:
                            merged_inputs = registry_ref._prepare_call_inputs(inputs, tool_params)
                            result = client_ref.call_tool(tool_name, merged_inputs)
                            # A hive-browser screenshot (run via terminal_exec) writes
                            # its JPEG to disk and prints a pointer; re-inline the image
                            # into the session so the agent sees it without a manual read.
                            result = _maybe_inline_browser_image(tool_name, result)
                            # MCP client already extracts content (returns str
                            # or {"_text": ..., "_images": ...} for image results).
                            # Handle legacy list format from HTTP transport.
                            if isinstance(result, list) and len(result) > 0:
                                if isinstance(result[0], dict) and "text" in result[0]:
                                    return result[0]["text"]
                                return result[0]
                            return result
                        except Exception as e:
                            inputs_str = json.dumps(inputs, default=str)
                            if len(inputs_str) > _INPUT_LOG_MAX_LEN:
                                inputs_str = inputs_str[:_INPUT_LOG_MAX_LEN] + "...(truncated)"
                            logger.error(
                                "MCP tool '%s' execution failed: %s\nInputs: %s",
                                tool_name,
                                e,
                                inputs_str,
                                exc_info=True,
                            )
                            return {"error": str(e)}

                    return executor

                tool_params = set(mcp_tool.input_schema.get("properties", {}).keys())
                self.register(
                    mcp_tool.name,
                    tool,
                    make_mcp_executor(client, mcp_tool.name, self, tool_params),
                )
                self._mcp_tool_names.add(mcp_tool.name)
                self._mcp_tool_clients[mcp_tool.name] = client
                self._mcp_server_tools[server_name].add(mcp_tool.name)
                admitted_names.append(mcp_tool.name)
                count += 1

            logger.info(
                "MCP Registry Load",
                extra={
                    "server": config.name,
                    "status": "success",
                    "tools_loaded": count,
                    "skipped_reason": None,
                },
            )
            logger.info(
                "MCP server '%s' admitted %d tool(s): %s",
                config.name,
                len(admitted_names),
                sorted(admitted_names),
            )
            return count

        except Exception as e:
            self._mcp_load_errors[server_config.get("name", "unknown")] = e
            logger.error(
                "MCP Registry Load",
                extra={
                    "server": server_config.get("name", "unknown"),
                    "status": "failed",
                    "tools_loaded": 0,
                    "skipped_reason": str(e),
                },
            )
            if "Connection closed" in str(e) and os.name == "nt":
                logger.debug(
                    "On Windows, check that the MCP subprocess starts (e.g. uv in PATH, "
                    "script path correct). Worker config uses base_dir = mcp_servers.json parent."
                )
            return 0

    def _prepare_call_inputs(
        self,
        inputs: dict[str, Any],
        tool_params: set[str],
        *,
        extra_env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Merge framework context into a tool call's LLM-supplied arguments.

        Shared by MCP and harness tools so both see identical context:
        session < execution context, injected only for params the tool
        declares, and authoritative over anything the LLM passed for a
        ``CONTEXT_PARAMS`` key.

        *extra_env* is the agent's identity env. An MCP subprocess already
        carries it in its own environment; an in-process terminal tool has
        to receive it through ``env`` or its child processes never see it.
        """
        # Build base context: session < execution (execution wins)
        base_context = dict(self._session_context)
        exec_ctx = _execution_context.get()
        if exec_ctx:
            base_context.update(exec_ctx)

        # Only inject context params the tool accepts
        filtered_context = {k: v for k, v in base_context.items() if k in tool_params}
        # Strip context params from LLM inputs — the framework
        # values are authoritative (prevents the LLM from passing
        # e.g. data_dir="/data" and overriding the real path).
        clean_inputs = {k: v for k, v in inputs.items() if k not in self.CONTEXT_PARAMS}
        merged_inputs = {**clean_inputs, **filtered_context}
        # Hand identity down to a terminal tool's subprocess via env,
        # so the hive-crm / hive-browser CLIs (which have no execution
        # context of their own) can name the caller and target the
        # right browser tab group. These are CONTEXT_PARAMS (not tool
        # args), routed here rather than passed positionally; gate on
        # the tool declaring `env` (the terminal tools) so nothing else
        # is touched.
        if "env" in tool_params:
            injected_env: dict[str, str] = dict(extra_env or {})
            if base_context.get("principal"):
                injected_env["HIVE_PRINCIPAL"] = str(base_context["principal"])
            # Browser CLI identity: the session id selects THIS agent's
            # tab group (the isolation the CONTEXT_PARAM gave in-process);
            # the display name labels the group in the side panel; the
            # storage path is where screenshots/snapshots spill. The
            # Chrome-connection choice stays a visible --browser-profile
            # flag, never injected — injecting it forced every worker
            # onto the default profile.
            if base_context.get("profile"):
                injected_env["HIVE_BROWSER_SESSION"] = str(base_context["profile"])
            if base_context.get("profile_display_name"):
                injected_env["HIVE_BROWSER_PROFILE_DISPLAY_NAME"] = str(base_context["profile_display_name"])
            if base_context.get("session_cwd"):
                injected_env["HIVE_STORAGE_PATH"] = str(base_context["session_cwd"])
            if injected_env:
                merged_inputs["env"] = {
                    **(merged_inputs.get("env") or {}),
                    **injected_env,
                }
        return merged_inputs

    def _register_harness_group(
        self,
        group: str,
        *,
        preserve_existing_tools: bool = True,
        log_collisions: bool = False,
    ) -> int:
        """Register the in-process tools of harness group *group*.

        Records them in the same server bookkeeping MCP servers use
        (``_mcp_server_tools`` / ``_mcp_full_catalog``) under the group
        name — that bookkeeping is what allowlists, ``@server:`` refs,
        the Tool Library and colony gating read. Idempotent: a second
        request for the same group (resync replay, duplicate config
        entries) is a no-op.
        """
        if group in self._harness_groups:
            return 0

        from framework.tools.harness_tools import build_harness_group

        harness_tools = build_harness_group(group, scope_env=self._identity_env)
        self._mcp_server_tools.setdefault(group, set())
        catalog: list[dict[str, Any]] = []
        registered: list[str] = []
        for ht in harness_tools:
            if preserve_existing_tools and ht.name in self._tools:
                origin = self._find_mcp_origin_server_for_tool(ht.name)
                if log_collisions and origin != group:
                    logger.warning(
                        "Harness tool '%s' from '%s' shadowed by '%s' (loaded first)",
                        ht.name,
                        group,
                        origin or "<existing>",
                    )
                continue
            tool = self._convert_mcp_tool_to_framework_tool(ht)
            self.register(ht.name, tool, self._make_harness_executor(ht))
            self._mcp_server_tools[group].add(ht.name)
            catalog.append({"name": ht.name, "description": ht.description, "input_schema": ht.input_schema, "provider": None})
            registered.append(ht.name)

        self._mcp_full_catalog[group] = catalog
        self._harness_groups[group] = (set(self._mcp_server_tools[group]), list(catalog))
        logger.info("Harness group '%s' registered %d tool(s): %s", group, len(registered), sorted(registered))
        return len(registered)

    def record_builtin_tools(self, group: str, names: list[str]) -> None:
        """Make already-registered in-process tools gateable under *group*.

        Allowlists, tool categories and the Tool Library only see tools
        recorded under a server or group name, so a tool registered
        directly (``browser_setup``) would otherwise never reach a queen's
        phase tools. Recorded like a harness group, so a credential resync
        keeps it.
        """
        names = [n for n in names if n in self._tools]
        members = self._mcp_server_tools.setdefault(group, set())
        members.update(names)
        catalog = [
            {"name": n, "description": self._tools[n].tool.description, "input_schema": self._tools[n].tool.parameters, "provider": None}
            for n in sorted(members)
        ]
        self._mcp_full_catalog[group] = catalog
        self._harness_groups[group] = (set(members), list(catalog))

    def _make_harness_executor(self, ht: Any) -> Callable[[dict], Any]:
        """Executor for an in-process harness tool (context in, MCP-shaped result out)."""

        def _fail(exc: BaseException, inputs: dict) -> dict[str, str]:
            inputs_str = json.dumps(inputs, default=str)
            if len(inputs_str) > _INPUT_LOG_MAX_LEN:
                inputs_str = inputs_str[:_INPUT_LOG_MAX_LEN] + "...(truncated)"
            logger.error("Harness tool '%s' execution failed: %s\nInputs: %s", ht.name, exc, inputs_str, exc_info=exc)
            return {"error": str(exc)}

        def executor(inputs: dict) -> Any:
            call_inputs = self._prepare_call_inputs(inputs, ht.params, extra_env=self._identity_env())
            try:
                result = ht.invoke(call_inputs)
            except Exception as exc:
                return _fail(exc, inputs)
            if inspect.isawaitable(result):

                async def _finish() -> Any:
                    try:
                        return _maybe_inline_browser_image(ht.name, await result)
                    except Exception as exc:
                        return _fail(exc, inputs)

                return _finish()
            return _maybe_inline_browser_image(ht.name, result)

        return executor

    def _find_mcp_origin_server_for_tool(self, tool_name: str) -> str | None:
        for server_name, tool_names in self._mcp_server_tools.items():
            if tool_name in tool_names:
                return server_name
        return None

    def _log_registry_snapshot(self, context: str) -> None:
        """Emit a one-line summary of the current tool registry.

        Called after every tool-list mutation (initial load + resync) so that
        operators can correlate "what tools does the queen have right now"
        with credential changes and MCP server lifecycle events. Per-server
        contents are already logged by `register_mcp_server`; this is just the
        rollup so the resync path also gets a single anchor line.
        """
        per_group_counts = {server: len(names) for server, names in self._mcp_server_tools.items()}
        harness_count = sum(len(names) for names, _catalog in self._harness_groups.values())
        logger.info(
            "ToolRegistry snapshot (%s): total=%d, harness=%d, mcp=%d, other=%d, per_group=%s",
            context,
            len(self._tools),
            harness_count,
            len(self._mcp_tool_names),
            len(self._tools) - harness_count - len(self._mcp_tool_names),
            per_group_counts,
        )

    _MCP_VERIFIED_MANIFEST_TOOL = "__aden_verified_manifest"

    def _compute_mcp_gate_cred_snapshot(self) -> tuple[dict[str, str], set[str]]:
        """Snapshot (tool→provider map, live provider set) for the admission gate.

        ``get_all_account_info()`` iterates every credential spec and loads
        each one, so this is the expensive part of building a gate. Callers
        that register many servers in one batch should compute it once and
        reuse it rather than calling this per server.
        """
        try:
            from aden_tools.credentials.store_adapter import CredentialStoreAdapter

            adapter = CredentialStoreAdapter.default()
            tool_provider_map = adapter.get_tool_provider_map()
            live_providers = {a.get("provider", "") for a in adapter.get_all_account_info() if a.get("provider")}
            return tool_provider_map, live_providers
        except Exception:
            logger.debug("Credential snapshot unavailable for MCP gate", exc_info=True)
            return {}, set()

    def _build_mcp_admission_gate(self, client: Any) -> tuple[Callable[[str], bool], Callable[[str], bool], dict[str, str]]:
        """Build per-server predicates that filter MCP tools at registration.

        Returns ``(admit, library_admit, tool_provider_map)``:
          * ``admit`` — strict gate used for queen tool registration. Drops
            credentialed tools whose provider has no live account, and
            drops credential-less tools missing from the verified manifest.
          * ``library_admit`` — looser gate used to populate the Tool
            Library catalog. Same as ``admit`` but admits credentialed
            tools regardless of whether the provider is authorized, so the
            UI can show greyed-out rows with a Connect button.
          * ``tool_provider_map`` — tool name → provider, snapshot taken
            at registration time so callers can stamp catalog entries.

        Rules:
          * The sentinel manifest tool itself is never admitted.
          * Credential-backed tools (provider in `tool_provider_map`) are
            admitted by ``admit`` only when at least one account exists
            for that provider; ``library_admit`` admits unconditionally.
          * Credential-less tools are admitted only when they appear in
            the server's verified manifest.
          * Servers that don't expose a manifest bypass the verified gate
            entirely (third-party MCP servers behave as before).
        """
        verified_names: set[str] = set()
        manifest_present = False
        # Only probe the sentinel when the server actually advertises it.
        # Calling ``__aden_verified_manifest`` unconditionally on every
        # MCP server at registration time (a) causes a bogus tool call
        # round-trip to every third-party server, (b) pollutes any
        # call-capturing fakes in tests, and (c) risks side effects on
        # servers that eagerly execute unknown tool names. Listing is
        # cheap and cached by the client; this keeps the manifest gate
        # active for aden-flavoured servers without penalising others.
        sentinel_advertised = False
        try:
            for t in client.list_tools():
                if getattr(t, "name", None) == self._MCP_VERIFIED_MANIFEST_TOOL:
                    sentinel_advertised = True
                    break
        except Exception:
            sentinel_advertised = False

        if sentinel_advertised:
            try:
                raw = client.call_tool(self._MCP_VERIFIED_MANIFEST_TOOL, {})
                parsed: Any = raw
                if isinstance(raw, str):
                    try:
                        parsed = json.loads(raw)
                    except json.JSONDecodeError:
                        parsed = None
                # Only treat the response as a manifest when it's a list
                # of strings. A malformed response shouldn't flip the gate
                # on and silently hide every real tool from the server.
                if isinstance(parsed, list) and all(isinstance(n, str) for n in parsed):
                    verified_names = set(parsed)
                    manifest_present = True
            except Exception:
                # Server advertised the sentinel but errored when called
                # — treat as no manifest; fall back to third-party bypass.
                pass

        # Reuse the batch-scoped snapshot when registering inside a
        # ``load_registry_servers`` loop; standalone calls recompute fresh.
        if self._mcp_gate_cred_snapshot is not None:
            tool_provider_map, live_providers = self._mcp_gate_cred_snapshot
        else:
            tool_provider_map, live_providers = self._compute_mcp_gate_cred_snapshot()

        def admit(tool_name: str) -> bool:
            if tool_name == self._MCP_VERIFIED_MANIFEST_TOOL:
                return False
            provider = tool_provider_map.get(tool_name)
            if provider:
                # Credentialed tool — needs an account.
                return provider in live_providers
            if not manifest_present:
                # Third-party MCP server: preserve legacy "admit everything".
                return True
            return tool_name in verified_names

        def library_admit(tool_name: str) -> bool:
            # Looser variant used for the Tool Library catalog: admit
            # credentialed tools regardless of provider connection. Still
            # respects the manifest sentinel and verified set so we don't
            # surface internal/dev tools to the UI.
            if tool_name == self._MCP_VERIFIED_MANIFEST_TOOL:
                return False
            if tool_provider_map.get(tool_name):
                return True
            if not manifest_present:
                return True
            return tool_name in verified_names

        return admit, library_admit, tool_provider_map

    def _convert_mcp_tool_to_framework_tool(self, mcp_tool: Any) -> Tool:
        """
        Convert an MCP tool to a framework Tool.

        Args:
            mcp_tool: MCPTool object

        Returns:
            Framework Tool object
        """
        # Extract parameters from MCP input schema
        input_schema = mcp_tool.input_schema
        properties = input_schema.get("properties", {})
        required = input_schema.get("required", [])

        # Strip framework-internal context params from LLM-facing schema.
        # The LLM can't know these values; they're auto-injected at call time.
        properties = {k: v for k, v in properties.items() if k not in self.CONTEXT_PARAMS}
        required = [r for r in required if r not in self.CONTEXT_PARAMS]

        # Convert to framework Tool format
        tool = Tool(
            name=mcp_tool.name,
            description=mcp_tool.description,
            parameters={
                "type": "object",
                "properties": properties,
                "required": required,
            },
            produces_image=bool(_IMAGE_TOOL_NAME_RE.search(mcp_tool.name or "")),
            concurrency_safe=mcp_tool.name in self.CONCURRENCY_SAFE_TOOLS,
        )

        return tool

    # ------------------------------------------------------------------
    # Provider-based tool filtering
    # ------------------------------------------------------------------

    def build_provider_index(self) -> None:
        """Build provider -> tool-name mapping from CREDENTIAL_SPECS.

        Populates ``_provider_index`` so :meth:`get_by_provider` works.
        Safe to call even if ``aden_tools`` is not installed (silently no-ops).
        """
        try:
            from aden_tools.credentials import CREDENTIAL_SPECS
        except ImportError:
            logger.debug("aden_tools not available, skipping provider index")
            return

        self._provider_index.clear()
        for spec in CREDENTIAL_SPECS.values():
            provider = spec.aden_provider_name
            if provider:
                if provider not in self._provider_index:
                    self._provider_index[provider] = set()
                self._provider_index[provider].update(spec.tools)

    def get_by_provider(self, provider: str) -> dict[str, Tool]:
        """Return registered tools that belong to *provider*.

        Lazily builds the provider index on first call.
        """
        if not self._provider_index:
            self.build_provider_index()
        tool_names = self._provider_index.get(provider, set())
        return {name: rt.tool for name, rt in self._tools.items() if name in tool_names}

    def get_tool_names_by_provider(self, provider: str) -> list[str]:
        """Return sorted registered tool names for *provider*."""
        if not self._provider_index:
            self.build_provider_index()
        tool_names = self._provider_index.get(provider, set())
        return sorted(name for name in self._tools if name in tool_names)

    def get_all_provider_tool_names(self) -> list[str]:
        """Return sorted names of all registered tools that belong to any provider."""
        if not self._provider_index:
            self.build_provider_index()
        all_names: set[str] = set()
        for names in self._provider_index.values():
            all_names.update(names)
        return sorted(name for name in self._tools if name in all_names)

    # ------------------------------------------------------------------
    # MCP credential resync
    # ------------------------------------------------------------------

    def set_mcp_registry_agent_path(self, agent_path: Path | None) -> None:
        """Remember agent dir so registry MCP servers reload after credential resync."""
        self._mcp_registry_agent_path = None if agent_path is None else Path(agent_path)

    def reload_registry_mcp_servers_after_resync(self) -> None:
        """Re-run ``mcp_registry.json`` resolution and register servers (post-resync)."""
        if self._mcp_registry_agent_path is None:
            return
        from framework.loader.mcp_registry import MCPRegistry

        try:
            reg = MCPRegistry()
            reg.initialize()
            configs, selection_max_tools = reg.load_agent_selection(self._mcp_registry_agent_path)
        except Exception as exc:
            logger.warning(
                "Failed to reload MCP registry servers after resync for '%s': %s",
                self._mcp_registry_agent_path.name,
                exc,
            )
            return
        if not configs:
            return
        self.load_registry_servers(
            configs,
            log_summary=True,
            preserve_existing_tools=True,
            log_collisions=True,
            max_tools=selection_max_tools,
        )

    def _snapshot_credentials(self) -> set[str]:
        """Return the set of credential filenames currently on disk."""
        try:
            return set(self._CREDENTIAL_DIR.iterdir()) if self._CREDENTIAL_DIR.is_dir() else set()
        except OSError:
            return set()

    def resync_mcp_servers_if_needed(self, *, force: bool = False) -> bool:
        """Restart MCP servers if credential files changed since last load.

        Compares the current credential directory listing against the snapshot
        taken when MCP servers were first loaded.  If new files appeared (e.g.
        user connected an OAuth account mid-session), disconnects all MCP
        clients and re-loads them so the new subprocess picks up the fresh
        credentials.

        ``force=True`` skips the credential-snapshot diff and ALWAYS rebuilds.
        Used by the credential save handler so re-authorising a provider
        (which can overwrite the same credential file in-place without
        changing its mtime) immediately rebuilds the catalog rather than
        waiting for some other change to nudge it.

        Note: Individual credential TTL/refresh is handled by the MCP server
        process internally -- it resolves tokens from the credential store
        on every tool call, not at startup. This method only handles the case
        where entirely new credential files appear.

        Returns True if a resync was performed, False otherwise.
        """
        if not self._mcp_clients or self._mcp_config_path is None:
            return False

        current = self._snapshot_credentials()
        current_aden_key = os.environ.get("ADEN_API_KEY")
        files_changed = current != self._mcp_cred_snapshot
        aden_key_changed = current_aden_key != self._mcp_aden_key_snapshot

        if not force and not files_changed and not aden_key_changed:
            return False

        if force and not files_changed and not aden_key_changed:
            reason = "Forced resync (credential save / explicit refresh)"
        else:
            reason = (
                "Credential files and ADEN_API_KEY changed"
                if files_changed and aden_key_changed
                else "ADEN_API_KEY changed"
                if aden_key_changed
                else "Credential files changed"
            )
        logger.info("%s — resyncing MCP servers", reason)

        # 1. Disconnect existing MCP clients
        self._cleanup_mcp_clients("during resync")

        # 2. Remove MCP-registered tools
        for name in self._mcp_tool_names:
            self._tools.pop(name, None)
        self._mcp_tool_names.clear()
        self._mcp_server_tools.clear()
        # Library catalog is rebuilt by register_mcp_server; clear it so
        # stale entries from servers that fail to re-register don't leak.
        self._mcp_full_catalog.clear()
        # Harness tools never left ``_tools``; put their bookkeeping back.
        for group, (names, catalog) in self._harness_groups.items():
            self._mcp_server_tools[group] = set(names)
            self._mcp_full_catalog[group] = list(catalog)

        # 3. Re-load MCP servers (spawns fresh subprocesses with new credentials)
        self.load_mcp_config(self._mcp_config_path)
        if self._mcp_registry_agent_path is not None:
            self.reload_registry_mcp_servers_after_resync()

        logger.info("MCP server resync complete")
        self._log_registry_snapshot("after resync_mcp_servers_if_needed")
        return True

    def cleanup(self) -> None:
        """Clean up all MCP client connections."""
        self._cleanup_mcp_clients()

    def _cleanup_mcp_clients(self, context: str = "") -> None:
        """Disconnect or release all tracked MCP clients for this registry."""
        if context:
            context = f" {context}"

        for client in self._mcp_clients:
            client_id = id(client)
            server_name = self._mcp_client_servers.get(client_id, client.config.name)
            try:
                if client_id in self._mcp_managed_clients:
                    from framework.loader.mcp_connection_manager import MCPConnectionManager

                    MCPConnectionManager.get_instance().release(server_name)
                else:
                    client.disconnect()
            except Exception as e:
                logger.warning(f"Error disconnecting MCP client{context}: {e}")
        self._mcp_clients.clear()
        self._mcp_client_servers.clear()
        self._mcp_managed_clients.clear()
        self._mcp_tool_clients.clear()

    def kill_mcp_for_tool(self, tool_name: str) -> bool:
        """Force-disconnect the MCP client that owns *tool_name*.

        Called from the timeout handler in ``execute_tool`` when a tool
        call hangs AND the server failed its liveness probe (see
        ``probe_mcp_for_tool``). Plain ``asyncio.wait_for`` cancellation
        cannot stop a sync executor running inside a thread pool (and
        therefore cannot stop the MCP subprocess), so we reach through to
        the client here and tear it down. The next ``call_tool`` triggers
        an automatic reconnect.

        Returns True if a client was found and disconnect was attempted.
        """
        client = self._mcp_tool_clients.get(tool_name)
        if client is None:
            return False
        if not getattr(client, "_connected", True):
            # Already torn down (e.g. by a concurrent timeout handler) —
            # don't stack a second teardown on an in-flight reconnect.
            return True
        try:
            logger.warning(
                "Force-disconnecting MCP client for hung tool '%s' on server '%s'",
                tool_name,
                getattr(client.config, "name", "?"),
            )
            client.disconnect()
        except Exception as exc:
            logger.warning("Error force-disconnecting MCP client for '%s': %s", tool_name, exc)
        return True

    def probe_mcp_for_tool(self, tool_name: str) -> str:
        """Classify the health of the MCP client/server behind *tool_name*.

        The timeout handler uses this to decide whether a hung call means
        the SHARED server is dead (kill + reconnect) or merely busy with a
        slow call (abandon this call, leave every other worker's transport
        alone). The 2026-06-11 incident: one slow browser_evaluate caused
        agent-side timeouts that force-killed the shared gcu-tools client
        for all workers, who then concluded "the browser is stuck".

        Returns:
            "alive":     server answered an MCP ping — do NOT kill.
            "resetting": a connect/disconnect/reconnect is already in
                         progress, or the client is already disconnected —
                         do NOT stack another teardown.
            "dead":      ping failed twice in a row (or with no calls in
                         flight) — killing is justified.
            "unknown":   no probe support (non-stdio/sse transport or no
                         client) — caller falls back to legacy behavior.
        """
        client = self._mcp_tool_clients.get(tool_name)
        if client is None:
            return "unknown"
        probe = getattr(client, "probe_liveness", None)
        if probe is None or getattr(client.config, "transport", None) not in {"stdio", "sse"}:
            return "unknown"
        if getattr(client, "lifecycle_busy", lambda: False)() or not getattr(client, "_connected", False):
            return "resetting"
        try:
            if probe():
                return "alive"
        except Exception as exc:
            logger.debug("Liveness probe errored for '%s': %s", tool_name, exc)
        # One failed ping on a busy server can be noise; require a second
        # strike unless nothing is in flight (idle + unresponsive = dead).
        failures = getattr(client, "consecutive_probe_failures", 1)
        inflight = getattr(client, "inflight_calls", 0)
        if failures >= 2 or inflight == 0:
            return "dead"
        return "resetting"

    def __del__(self):
        """Destructor to ensure cleanup."""
        self.cleanup()


def tool(
    description: str | None = None,
    name: str | None = None,
) -> Callable:
    """
    Decorator to mark a function as a tool.

    Usage:
        @tool(description="Fetch lead from GTM table")
        def gtm_fetch_lead(lead_id: str) -> dict:
            return {"lead_data": {...}}
    """

    def decorator(func: Callable) -> Callable:
        func._tool_metadata = {
            "name": name or func.__name__,
            "description": description or func.__doc__,
        }
        return func

    return decorator
