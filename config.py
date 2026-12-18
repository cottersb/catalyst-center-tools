"""
Configuration module for Cisco DNA Center / Catalyst Center API interactions.

Reads configuration from the process environment. For local development, copy
`.env.example` to `.env` and fill in real values. The `.env` file is loaded with
a small stdlib-only helper (no python-dotenv) and is gitignored — never commit it.

Keys present in `.env` replace the process environment. A saved file is the
controller the next run uses, even when the launcher still holds an old IP.
Keys the file does not set still come from the environment, so CI can inject
secrets without a file.

More than one controller lives in `controllers.env` (also gitignored). Each
block is one location. Tools then take `--controller NAME` or `--all`.

Each controller can set `CATALYST_API_VERSION` (for example `3.1.6`) to pin the
release the tools assume. Left empty or `auto`, the release is read from the
controller after login. See catalyst_versions.py and catalyst_endpoints.py.

For the template audit, `NAME` is the controller's 4-letter site code, and the
optional `TEMPLATE_PROJECT` names the Template Programmer project to audit.
"""

import base64
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import catalyst_endpoints
import catalyst_versions


class ControllerConfigError(Exception):
    """A controller block or the environment is missing a required setting."""


class ControllerSelectionError(Exception):
    """The requested controller names are not in the configured list."""


def _parse_env_lines(lines):
    """
    Parse KEY=VALUE lines into a dict.

    Supports blank lines, # comments, and optional single/double quotes.
    Does not implement variable expansion or multiline values.
    """
    data = {}
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue

        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue

        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        data[key] = value
    return data


def _local_file(name):
    """./name when present, else name next to this module (source checkouts)."""
    cwd_path = Path.cwd() / name
    if cwd_path.is_file():
        return cwd_path
    return Path(__file__).resolve().parent / name


def env_file_path(path=None, *, for_write=False):
    """
    Explicit path, else ./.env when present, else .env next to this module.

    When for_write is True and neither file exists yet, prefer ./.env so a new
    preference key is created next to where the operator ran the menu.
    """
    if path is not None:
        return Path(path)
    cwd_path = Path.cwd() / ".env"
    if cwd_path.is_file():
        return cwd_path
    module_path = Path(__file__).resolve().parent / ".env"
    if module_path.is_file() or not for_write:
        return module_path
    return cwd_path


def _load_env_file(path=None):
    """
    Load KEY=VALUE pairs from a .env file, replacing any value already set.
    """
    path = env_file_path(path)
    if not path.is_file():
        return

    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return

    for key, value in _parse_env_lines(text.splitlines()).items():
        # The saved file wins over a stale value injected by the launcher.
        os.environ[key] = value


def _env_bool(name, default="false"):
    """Parse a truthy env string (true/1/yes); missing uses default."""
    return os.getenv(name, default).lower() in ("true", "1", "yes")


def _rewrite_env_key(path, key, value=None):
    """
    Append, update, or remove one KEY= in a .env file.

    Other lines (including comments and blank lines) are left as-is. When value
    is None the key is removed. Creates the file only when writing a value and
    the path does not exist yet.
    """
    path = Path(path)
    if path.is_file():
        try:
            lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        except OSError as exc:
            raise ControllerConfigError(f".env file not readable: {path}") from exc
    else:
        if value is None:
            return path
        lines = []

    prefix = f"{key}="
    export_prefix = f"export {key}="
    kept = []
    replaced = False
    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith(prefix) or stripped.startswith(export_prefix):
            if value is None:
                replaced = True
                continue
            ending = "\n" if line.endswith("\n") else ""
            kept.append(f"{key}={value}{ending}")
            replaced = True
            continue
        kept.append(line)

    if value is not None and not replaced:
        if kept and not kept[-1].endswith("\n"):
            kept[-1] = kept[-1] + "\n"
        kept.append(f"{key}={value}\n")

    try:
        if not kept:
            if path.is_file():
                path.write_text("", encoding="utf-8")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(kept), encoding="utf-8")
    except OSError as exc:
        raise ControllerConfigError(f".env file not writable: {path}") from exc
    return path


def update_env_key(key, value, path=None):
    """Set KEY=VALUE in .env (append or replace that key only). Reloads into os.environ."""
    target = env_file_path(path, for_write=True)
    _rewrite_env_key(target, key, str(value))
    os.environ[key] = str(value)
    return target


def remove_env_key(key, path=None):
    """Remove KEY from .env if present. Drops it from os.environ too."""
    target = env_file_path(path, for_write=True)
    _rewrite_env_key(target, key, None)
    os.environ.pop(key, None)
    return target


def clean_reports_always(*, reload=True):
    """
    True when CLEAN_REPORTS_ALWAYS is set in .env (or the process environment).

    Reloads .env by default so menu prefs still apply when controllers.env
    supplies controller credentials.
    """
    if reload:
        _load_env_file()
    return _env_bool("CLEAN_REPORTS_ALWAYS", "false")


def set_clean_reports_always(enabled, path=None):
    """
    Persist or clear CLEAN_REPORTS_ALWAYS in .env only.

    enabled True writes CLEAN_REPORTS_ALWAYS=1 (creates the key, and the file
    when needed). enabled False removes the key; it does not write =0.
    """
    if enabled:
        return update_env_key("CLEAN_REPORTS_ALWAYS", "1", path=path)
    return remove_env_key("CLEAN_REPORTS_ALWAYS", path=path)


def _bool_value(value, default=False):
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower() in ("true", "1", "yes")


def _basic_auth_header(username, password):
    raw = f"{username}:{password}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _split_blocks(text):
    """Split a controllers file on blank lines. Comment-only lines stay in the block."""
    blocks = []
    current = []
    for line in text.splitlines():
        if not line.strip():
            if current:
                blocks.append(current)
                current = []
            continue
        current.append(line)
    if current:
        blocks.append(current)
    return blocks


@dataclass(frozen=True)
class Controller:
    """
    One Catalyst Center: host, credentials, and the API URLs for its release.

    api_version is the optional CATALYST_API_VERSION override. Empty means the
    release is detected after login (see auth.get_token). template_project is
    the optional TEMPLATE_PROJECT (the template audit's project; empty = none).
    The controller's NAME doubles as its site code in the template audit.
    """

    name: str
    ip: str
    port: int
    auth_header: str
    verify_ssl: bool
    api_version: str = ""
    template_project: str = ""

    @property
    def base_url(self):
        return f"https://{self.ip}:{self.port}"

    @property
    def version(self):
        """ApiVersion in effect: override, detected release, or the baseline."""
        return catalyst_versions.get_api_version(self)

    def endpoint(self, operation, **path_params):
        """URL of an API operation for this controller's release."""
        return catalyst_endpoints.endpoint_url(self, operation, **path_params)

    @property
    def auth_url(self):
        return self.endpoint("auth_token")

    @property
    def devices_url(self):
        return self.endpoint("network_devices")

    @property
    def modules_url(self):
        return self.endpoint("device_modules")

    @property
    def devices_sync_url(self):
        return self.endpoint("network_device_sync")

    @property
    def commands_url(self):
        return self.endpoint("command_runner_read")

    @property
    def sites_url(self):
        return self.endpoint("sites")

    @property
    def view_groups_url(self):
        return self.endpoint("report_view_groups")

    @property
    def reports_url(self):
        return self.endpoint("reports")

    @property
    def task_base_url(self):
        return self.endpoint("task", task_id="").rstrip("/")

    @property
    def file_base_url(self):
        return self.endpoint("file", file_id="").rstrip("/")


def _auth_header_from_mapping(data):
    """
    Auth header from a block or the environment.

    CATALYST_AUTH_HEADER wins when it is set. Otherwise username and password
    are encoded as Basic. Returns None when neither form is present.
    """
    header = (data.get("CATALYST_AUTH_HEADER") or "").strip()
    if header:
        return header
    username = (data.get("CATALYST_USERNAME") or "").strip()
    password = data.get("CATALYST_PASSWORD")
    if username and password is not None and str(password) != "":
        return _basic_auth_header(username, password)
    return None


def _missing_credential_field(data):
    """Field name to report when a block has no usable credential. Never the value."""
    username = (data.get("CATALYST_USERNAME") or "").strip()
    password = data.get("CATALYST_PASSWORD")
    has_password = password is not None and str(password) != ""
    if username and not has_password:
        return "CATALYST_PASSWORD"
    if has_password and not username:
        return "CATALYST_USERNAME"
    return "CATALYST_AUTH_HEADER or CATALYST_USERNAME and CATALYST_PASSWORD"


def _api_version_value(data, label):
    """Normalized CATALYST_API_VERSION from a block or the environment ("" = detect)."""
    try:
        return catalyst_versions.normalize_override(data.get("CATALYST_API_VERSION"))
    except ValueError:
        raise ControllerConfigError(
            f"{label}: invalid CATALYST_API_VERSION (use a release such as 3.1.6, or auto)"
        )


def _label_for(data, index):
    name = (data.get("NAME") or "").strip()
    ip = (data.get("CATALYST_IP") or "").strip()
    if name:
        return name
    if ip:
        return ip
    return f"block {index}"


def _valid_name(name):
    if not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name:
        return False
    return True


def controllers_from_text(text):
    """
    Build controllers from a controllers.env body.

    A blank line separates locations. Raises ControllerConfigError without
    including passwords or auth header values.
    """
    parsed = []
    for lines in _split_blocks(text):
        data = _parse_env_lines(lines)
        if data:
            parsed.append(data)
    if not parsed:
        raise ControllerConfigError("controllers file has no locations")

    multiple = len(parsed) > 1
    controllers = []
    seen = set()
    for index, data in enumerate(parsed, start=1):
        label = _label_for(data, index)
        ip = (data.get("CATALYST_IP") or "").strip()
        if not ip:
            raise ControllerConfigError(f"{label}: missing CATALYST_IP")

        name = (data.get("NAME") or "").strip()
        if not name:
            if multiple:
                raise ControllerConfigError(f"{label}: missing NAME")
            name = ip
        if not _valid_name(name):
            raise ControllerConfigError(f"{label}: invalid NAME")
        if name in seen:
            raise ControllerConfigError(f"duplicate controller name {name}")
        seen.add(name)

        raw_port = data.get("CATALYST_PORT")
        if raw_port is None or str(raw_port).strip() == "":
            port = 443
        else:
            try:
                port = int(str(raw_port).strip())
            except ValueError:
                raise ControllerConfigError(f"{name}: invalid CATALYST_PORT")

        header = _auth_header_from_mapping(data)
        if not header:
            missing = _missing_credential_field(data)
            raise ControllerConfigError(f"{name}: missing {missing}")

        verify_ssl = _bool_value(data.get("CATALYST_VERIFY_SSL"), default=False)
        api_version = _api_version_value(data, name)
        controllers.append(Controller(
            name=name,
            ip=ip,
            port=port,
            auth_header=header,
            verify_ssl=verify_ssl,
            api_version=api_version,
            template_project=(data.get("TEMPLATE_PROJECT") or "").strip(),
        ))
    return controllers


def controller_from_environ():
    """One controller from CATALYST_* in the process environment (after .env)."""
    ip = os.getenv("CATALYST_IP")
    port = int(os.getenv("CATALYST_PORT", "443"))
    name = (ip or "").strip() or "default"
    data = {
        "CATALYST_AUTH_HEADER": os.getenv("CATALYST_AUTH_HEADER") or "",
        "CATALYST_USERNAME": os.getenv("CATALYST_USERNAME") or "",
        "CATALYST_PASSWORD": os.getenv("CATALYST_PASSWORD"),
    }
    # Password may be unset. Treat a missing env var as absent, not empty.
    if os.getenv("CATALYST_PASSWORD") is None:
        data.pop("CATALYST_PASSWORD")
    return Controller(
        name=name,
        ip=ip,
        port=port,
        auth_header=_auth_header_from_mapping(data),
        verify_ssl=_env_bool("CATALYST_VERIFY_SSL", "false"),
        api_version=_api_version_value(
            {"CATALYST_API_VERSION": os.getenv("CATALYST_API_VERSION")}, name
        ),
        template_project=(os.getenv("TEMPLATE_PROJECT") or "").strip(),
    )


def controllers_file_path(path=None):
    """Explicit path, else CATALYST_CONTROLLERS_FILE, else ./controllers.env."""
    if path is not None:
        return Path(path)
    env_path = os.getenv("CATALYST_CONTROLLERS_FILE")
    if env_path:
        return Path(env_path)
    return _local_file("controllers.env")


def load_controllers(path=None):
    """
    Locations from controllers.env when that file exists.

    Otherwise one controller from the process environment. An explicit path
    is always read. Pass a path that is not a file and this raises.
    """
    if path is not None:
        file_path = Path(path)
        if not file_path.is_file():
            raise ControllerConfigError(f"controllers file not found: {file_path}")
        try:
            text = file_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ControllerConfigError(f"controllers file not readable: {file_path}") from exc
        return controllers_from_text(text)

    file_path = controllers_file_path()
    if not file_path.is_file():
        return [controller_from_environ()]
    try:
        text = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ControllerConfigError(f"controllers file not readable: {file_path}") from exc
    return controllers_from_text(text)


def resolve_controller(controller=None):
    """The controller argument, or the process default."""
    if controller is None:
        return active
    return controller


def _controller_names(controllers):
    return ", ".join(controller.name for controller in controllers)


def _select_names(controllers, names):
    by_name = {controller.name: controller for controller in controllers}
    selected = []
    seen = set()
    for name in names:
        if name not in by_name:
            known = _controller_names(controllers)
            raise ControllerSelectionError(
                f"Unknown controller {name!r}. Known controllers: {known}."
            )
        if name in seen:
            continue
        seen.add(name)
        selected.append(by_name[name])
    return selected


def select_controllers(controllers=None, *, names=None, all_controllers=False, allow_all=True):
    """
    Choose which configured controllers a command runs against.

    One configured controller runs as-is. Several require --controller and/or
    --all. --controller with --all keeps only the named subset. allow_all
    is false for tools that must stay on a single controller.
    """
    if controllers is None:
        controllers = load_controllers()
    if not controllers:
        raise ControllerSelectionError("No Catalyst Center controllers are configured.")

    if names and all_controllers:
        return _select_names(controllers, names)

    if names:
        if not allow_all and len(names) != 1:
            raise ControllerSelectionError(
                "Pass a single --controller NAME. "
                f"Known controllers: {_controller_names(controllers)}."
            )
        return _select_names(controllers, names)

    if all_controllers:
        if not allow_all:
            raise ControllerSelectionError(
                "Pass --controller NAME. "
                f"Known controllers: {_controller_names(controllers)}."
            )
        return list(controllers)

    if len(controllers) == 1:
        return list(controllers)

    hint = "--controller NAME or --all" if allow_all else "--controller NAME"
    raise ControllerSelectionError(
        f"Multiple controllers are configured ({_controller_names(controllers)}). "
        f"Pass {hint}."
    )


def add_controller_arguments(parser, *, allow_all=True):
    """Add --controller and, for read-only tools, --all."""
    parser.add_argument(
        "--controller",
        action="append",
        default=None,
        metavar="NAME",
        help=(
            "Location name from controllers.env. Repeat for more than one. "
            "Optional when only one controller is configured."
        ),
    )
    if allow_all:
        parser.add_argument(
            "--all",
            action="store_true",
            help="Run every location in controllers.env.",
        )


def timestamp():
    """Local time as YYYYMMDD_HHMMSS, for default output names."""
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def location_output_base(base, controller, multiple):
    """Prefix the file name when a run covers more than one location."""
    if not multiple:
        return base
    path = Path(base)
    return str(path.with_name(f"{controller.name}_{path.name}"))


def output_base(output, default_prefix, controller, multiple):
    """The -o name, else <default_prefix>_<timestamp>, prefixed per location when several run."""
    return location_output_base(output or f"{default_prefix}_{timestamp()}", controller, multiple)


def worst_status(current, new):
    """Prefer a hard failure (anything other than 0 or 2), then 2 (update_buildings: failed or unmatched rows)."""
    def rank(code):
        if code == 0:
            return 0
        if code == 2:
            return 1
        return 2

    if rank(new) > rank(current):
        return new
    return current


def run_for_controllers(args, run_one, *, allow_all=True):
    """
    Run run_one(args, controller, multiple) for each selected controller.

    A failure on one location is reported and the rest still run. The return
    value is the worst status from those runs.
    """
    try:
        selected = select_controllers(
            names=getattr(args, "controller", None),
            all_controllers=bool(getattr(args, "all", False)),
            allow_all=allow_all,
        )
    except (ControllerConfigError, ControllerSelectionError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    multiple = len(selected) > 1
    status = 0
    for controller in selected:
        print(f"Controller {controller.name} ({controller.ip})")
        try:
            code = run_one(args, controller, multiple)
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            code = 1
        status = worst_status(status, 0 if code is None else code)
    return status


_load_env_file()

_controllers_path = controllers_file_path()
_using_controllers_file = _controllers_path.is_file()
active = load_controllers()[0]

# Module-level names match the default controller at import. HTTP helpers
# take a controller argument and read URLs from that object at call time.
ip_add = active.ip
port = active.port
base_url = active.base_url
auth_url = active.auth_url
devices_url = active.devices_url
modules_url = active.modules_url
devices_sync_url = active.devices_sync_url
commands_url = active.commands_url
sites_url = active.sites_url
view_groups_url = active.view_groups_url
reports_url = active.reports_url
task_base_url = active.task_base_url
file_base_url = active.file_base_url
auth_header = active.auth_header
verify_ssl = active.verify_ssl

if not _using_controllers_file and ip_add:
    print(f"Catalyst Center: {ip_add}")

# Silence per-request "Unverified HTTPS request" warnings when verification
# is disabled. Default true so script output is usable. Set the env var to
# false to show the warnings again. This flag stays process-global.
suppress_insecure_ssl_warning = _env_bool(
    "CATALYST_SUPPRESS_INSECURE_SSL_WARNING", "true"
)
_env_verify_ssl = _env_bool("CATALYST_VERIFY_SSL", "false")

if not _env_verify_ssl and suppress_insecure_ssl_warning:
    try:
        import urllib3

        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    except Exception:
        pass
