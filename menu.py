"""
Interactive menu for the Catalyst Center tools.

`python menu.py` asks which tool to run, then Run, View options, or Advanced.
Each tool is still a normal CLI: this menu builds the same arguments and calls
that module's main().
"""

import argparse
import importlib
import shlex
import sys
import time
from pathlib import Path

import app_version
import audit_engine
import check_cdp_isis
import check_redundancy
import cleanup_reports
import config


class QuitMenu(Exception):
    """The operator left the menu."""


class Cancelled(Exception):
    """The operator backed out of the current prompt."""


# Same role lists as the CLI tools (stripped dashes for the checklist labels).
CDP_MARKERS = tuple(marker.strip("-") for marker in check_cdp_isis.DEFAULT_MARKERS)
REDUNDANCY_MARKERS = check_redundancy.AUDIT_ROLES
SITE_TYPES = ("area", "building", "floor")

LOCATION_HELP = (
    "locations — one configured controller is used automatically. "
    "Several: All locations, or NAME values from controllers.env."
)


def format_num(value):
    """Render 15.0 as 15 and leave other numbers alone."""
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return str(value)


def format_command(script, argv):
    """Shell-shaped command for the operator to read. No secrets are included."""
    parts = ["python", script, *argv]
    return " ".join(shlex.quote(str(part)) for part in parts)


class Prompter:
    """Numbered prompts. input_fn and output_fn make the loop testable."""

    def __init__(self, input_fn=None, output_fn=None):
        self.input_fn = input_fn or input
        self.output_fn = output_fn or print

    def say(self, text=""):
        self.output_fn(text)

    def ask(self, prompt):
        try:
            return self.input_fn(prompt).strip()
        except EOFError:
            self.say("")
            raise QuitMenu()

    def choose(self, title, labels, *, default_index=None, allow_back=False):
        """
        Ask for one numbered entry. Returns the selected index.

        Letter keys are reserved: q quits the menu, and b goes back when
        allow_back is set. Anything else that is not a listed number re-prompts.
        """
        while True:
            self.say("")
            if title:
                self.say(title)
            for index, label in enumerate(labels, start=1):
                self.say(f"  {index}. {label}")
            if allow_back:
                self.say("  b. Back")
            self.say("  q. Quit")
            if default_index is None:
                prompt = "Choice: "
            else:
                prompt = f"Choice [{default_index + 1}]: "
            raw = self.ask(prompt)
            key = raw.lower()
            if key == "q":
                raise QuitMenu()
            if allow_back and key == "b":
                raise Cancelled()
            if raw == "" and default_index is not None:
                return default_index
            if raw.isdigit():
                number = int(raw)
                if 1 <= number <= len(labels):
                    return number - 1
            if allow_back:
                self.say("Enter a number from the list, b to go back, or q to quit.")
            else:
                self.say("Enter a number from the list, or q to quit.")

    def choose_many(self, title, labels, *, empty_means="none", minimum=0, allow_back=True):
        """
        Checkbox-style prompt.

        Enter selects every label when empty_means is "all", otherwise none.
        Typed numbers are comma-separated. The result keeps catalog order.
        Letter keys: q quits; b alone goes back when allow_back is set.
        """
        while True:
            self.say("")
            self.say(title)
            for index, label in enumerate(labels, start=1):
                self.say(f"  {index}. {label}")
            if allow_back:
                self.say("  b. Back")
            self.say("  q. Quit")
            if empty_means == "all":
                hint = "comma-separated numbers, Enter for all"
            else:
                hint = "comma-separated numbers, Enter for none"
            raw = self.ask(f"Included ({hint}): ")
            key = raw.lower()
            if key == "q":
                raise QuitMenu()
            if allow_back and key == "b":
                raise Cancelled()
            parts = [part.strip() for part in raw.split(",") if part.strip()]
            if allow_back and any(part.lower() == "b" for part in parts):
                self.say("Enter b alone to go back.")
                continue
            if any(part.lower() == "q" for part in parts):
                self.say("Enter q alone to quit.")
                continue
            if raw == "":
                chosen = list(labels) if empty_means == "all" else []
            else:
                chosen = _parse_indexes(raw, labels)
                if chosen is None:
                    self.say("Enter one or more numbers from the list, separated by commas.")
                    continue
            if len(chosen) < minimum:
                self.say(f"Select at least {minimum}.")
                continue
            return chosen

    def text(self, label, default):
        raw = self.ask(f"{label} [{default}]: ")
        if raw == "":
            return default
        return raw

    def optional(self, label, blank):
        """Empty input returns "" so the caller can keep the tool's default."""
        return self.ask(f"{label} [{blank}]: ")

    def lines(self, label, default_display):
        """
        One value per line. A blank first line returns [] (caller keeps the default).
        A later blank line ends the list.
        """
        self.say("")
        self.say(label)
        self.say(f"Default if left empty: {default_display}")
        self.say("One per line. A blank line finishes.")
        collected = []
        first = True
        while True:
            raw = self.ask("> ")
            if raw == "":
                if first:
                    return []
                return collected
            collected.append(raw)
            first = False

    def required(self, label):
        while True:
            raw = self.ask(f"{label}: ")
            if raw:
                return raw
            self.say("A value is required.")

    def existing_file(self, label, *, required=False):
        while True:
            if required:
                raw = self.ask(f"{label}: ")
            else:
                raw = self.ask(f"{label} [none]: ")
            if raw == "":
                if required:
                    self.say("Enter a file path.")
                    continue
                return ""
            if _is_file(raw):
                return raw
            self.say(f"File not found: {raw}")

    def number(self, label, default, *, kind=int, low=None, positive=False):
        while True:
            raw = self.ask(f"{label} [{format_num(default)}]: ")
            if raw == "":
                return default
            try:
                value = kind(raw)
            except ValueError:
                self.say("Enter a number.")
                continue
            if positive and value <= 0:
                self.say("Enter a number greater than 0.")
                continue
            if low is not None and value < low:
                self.say(f"Enter a number of {format_num(low)} or more.")
                continue
            return value

    def confirm(self, message, *, default_yes=False, only_y=False):
        suffix = "[Y/n]" if default_yes else "[y/N]"
        raw = self.ask(f"{message} {suffix}: ")
        if only_y:
            return raw.lower() == "y"
        if default_yes:
            return raw.lower() not in ("n", "no")
        return raw.lower() in ("y", "yes")

    def pause(self):
        self.ask("Press Enter to continue: ")


def _is_file(path):
    return Path(path).is_file()


def _parse_indexes(raw, labels):
    picked = set()
    parts = [part.strip() for part in raw.split(",")]
    parts = [part for part in parts if part]
    if not parts:
        return None
    for part in parts:
        if not part.isdigit():
            return None
        number = int(part)
        if number < 1 or number > len(labels):
            return None
        picked.add(number - 1)
    return [labels[index] for index in range(len(labels)) if index in picked]


def require_controllers(ui):
    try:
        controllers = config.load_controllers()
    except (config.ControllerConfigError, config.ControllerSelectionError) as exc:
        ui.say(f"Error: {exc}")
        raise Cancelled() from exc
    if not controllers:
        ui.say("Error: No Catalyst Center controllers are configured.")
        raise Cancelled()
    return controllers


def controller_args(ui, controllers, *, allow_all):
    """
    Flags for the selected locations.

    One controller adds nothing. Several read-only tools offer All locations
    or a checklist of NAME values. Buildings offers the names only.
    """
    if len(controllers) == 1:
        ui.say(f"Location: {controllers[0].name}")
        return []

    names = [controller.name for controller in controllers]
    title = "Configured locations: " + ", ".join(names)
    if not allow_all:
        index = ui.choose(title, names, allow_back=True)
        return ["--controller", names[index]]

    choice = ui.choose(
        title,
        ["All locations", "Choose locations"],
        allow_back=True,
    )
    if choice == 0:
        return ["--all"]

    picked = ui.choose_many(
        "Select locations",
        names,
        empty_means="none",
        minimum=1,
        allow_back=True,
    )
    args = []
    for name in picked:
        args.extend(["--controller", name])
    return args


def _changed(value, default):
    return float(value) != float(default)


def marker_args(ui, known):
    selected = ui.choose_many(
        "Hostname markers",
        list(known),
        empty_means="all",
        minimum=1,
        allow_back=True,
    )
    extra_line = ui.optional("Additional markers (comma-separated)", "none")
    extras = [part.strip() for part in extra_line.split(",") if part.strip()]
    if not extras and selected == list(known):
        return []
    return ["--markers", ",".join(selected + extras)]


def retry_args(ui):
    """Retry conflicts with skipping retry, so this is one choice."""
    choice = ui.choose(
        "Failed devices",
        ["Retry failed devices", "Do not retry"],
        default_index=0,
        allow_back=True,
    )
    if choice == 1:
        return ["--no-retry"]
    wait = ui.number("Seconds to wait after resync", 15, kind=float, low=0)
    retries = ui.number("Max retries", 1, kind=int, low=0)
    args = []
    if _changed(wait, 15):
        args.extend(["--resync-wait", format_num(wait)])
    if _changed(retries, 1):
        args.extend(["--max-retries", str(retries)])
    return args


def common_run_args(ui, output_blank, controllers, *, allow_all=True):
    output = ui.optional("Output base name", output_blank)
    batch = ui.number("Batch size", 20, kind=int, low=1)
    timeout = ui.number("Timeout seconds", 180, kind=float, positive=True)
    args = []
    if output:
        args.extend(["-o", output])
    if _changed(batch, 20):
        args.extend(["--batch-size", str(batch)])
    if _changed(timeout, 180):
        args.extend(["--timeout", format_num(timeout)])
    args.extend(retry_args(ui))
    args.extend(controller_args(ui, controllers, allow_all=allow_all))
    return args


def run_read_only(ui, *, allow_all=True):
    controllers = require_controllers(ui)
    return controller_args(ui, controllers, allow_all=allow_all)


def form_commands(ui):
    controllers = require_controllers(ui)
    commands = ui.lines(
        "Commands",
        "show version, show inventory (ignored when a commands file is set and this stays empty)",
    )
    commands_file = ui.existing_file("Commands file", required=False)
    args = list(commands)
    if commands_file:
        args.extend(["-f", commands_file])
    args.extend(
        common_run_args(ui, "dnac_inventory_TIMESTAMP", controllers, allow_all=True)
    )
    return args


def form_cdp(ui):
    controllers = require_controllers(ui)
    args = marker_args(ui, CDP_MARKERS)
    args.extend(
        common_run_args(ui, "cdp_isis_gaps_TIMESTAMP", controllers, allow_all=True)
    )
    return args


def form_redundancy(ui):
    controllers = require_controllers(ui)
    args = marker_args(ui, REDUNDANCY_MARKERS)
    uplinks = ui.number("Minimum uplinks", 2, kind=int, low=1)
    if _changed(uplinks, 2):
        args.extend(["--min-uplinks", str(uplinks)])
    args.extend(
        common_run_args(ui, "redundancy_TIMESTAMP", controllers, allow_all=True)
    )
    return args


def form_power(ui):
    controllers = require_controllers(ui)
    site = ui.text("Site", "Global")
    timeout = ui.number("Timeout seconds", 600, kind=float, positive=True)
    output = ui.optional("Output base name", "switch_power_TIMESTAMP")
    args = []
    if site != "Global":
        args.extend(["--site", site])
    if _changed(timeout, 600):
        args.extend(["--timeout", format_num(timeout)])
    if output:
        args.extend(["-o", output])
    args.extend(controller_args(ui, controllers, allow_all=True))
    return args


def run_buildings(ui):
    controllers = require_controllers(ui)
    args = ["export", "-o", "buildings_current.csv"]
    args.extend(controller_args(ui, controllers, allow_all=False))
    return args


def maybe_clear_clean_reports_always(ui):
    """Offer to drop CLEAN_REPORTS_ALWAYS from .env (Clean old reports path)."""
    if not config.clean_reports_always():
        return
    if not ui.confirm("Clear always-clean-at-menu-start preference?"):
        return
    try:
        config.set_clean_reports_always(False)
    except config.ControllerConfigError as exc:
        ui.say(f"Error: {exc}")
        return
    ui.say("Cleared CLEAN_REPORTS_ALWAYS. The menu will ask again next time.")


def run_cleanup_reports(ui):
    """Dry-run with the script defaults; no controller needed."""
    maybe_clear_clean_reports_always(ui)
    return []


def form_cleanup_reports(ui):
    maybe_clear_clean_reports_always(ui)
    days = ui.number("Keep reports newer than (days)", 30, kind=int, low=0)
    directory = ui.optional("Directory", ".")
    args = []
    if _changed(days, 30):
        args.extend(["--days", str(days)])
    if directory and directory != ".":
        args.extend(["--dir", directory])
    if ui.confirm("Delete files (not a dry run)?"):
        if not ui.confirm(
            "This will permanently delete old report files. Continue?",
            only_y=True,
        ):
            ui.say("Not started.")
            raise Cancelled()
        args.append("--apply")
    return args


def _show_clean_reports_plan(ui, to_delete, kept, *, now):
    ui.say("")
    ui.say(
        f"Old local reports: {len(to_delete)} would be removed, "
        f"{len(kept)} kept (retention {cleanup_reports.DEFAULT_DAYS} day(s))."
    )
    ui.say("Would remove:")
    for path in to_delete:
        age = cleanup_reports.format_age_days(path, now)
        family = cleanup_reports.report_family(path)
        ui.say(f"  {path.name}  (family {family}, {age:.1f} days old)")
    ui.say("Would keep:")
    for path in kept:
        age = cleanup_reports.format_age_days(path, now)
        family = cleanup_reports.report_family(path)
        ui.say(f"  {path.name}  (family {family}, {age:.1f} days old)")


def _apply_clean_reports(ui, to_delete):
    deleted, errors = cleanup_reports.delete_files(to_delete)
    for message in errors:
        ui.say(message)
    if errors:
        ui.say(f"Deleted {deleted} file(s); {len(errors)} failed.")
        return
    ui.say(f"Deleted {deleted} file(s).")


def maybe_auto_clean_reports(ui, *, directory="."):
    """
    At menu start: list old reports and prompt y/n/a (default N).

    a writes CLEAN_REPORTS_ALWAYS=1 into .env. When that pref is already set,
    clean without asking. Skips the prompt when nothing is eligible.
    """
    # Prefs live in .env even when controllers.env supplies credentials.
    always = config.clean_reports_always(reload=True)
    try:
        files = cleanup_reports.list_report_files(directory)
    except FileNotFoundError:
        return

    now = time.time()
    to_delete, kept = cleanup_reports.plan_deletions(
        files, days=cleanup_reports.DEFAULT_DAYS, now=now
    )
    if not to_delete:
        return

    _show_clean_reports_plan(ui, to_delete, kept, now=now)

    if always:
        ui.say("CLEAN_REPORTS_ALWAYS is set; cleaning now.")
        _apply_clean_reports(ui, to_delete)
        return

    while True:
        raw = ui.ask("Clean old reports now? [y/N/a] (a = always): ")
        answer = raw.lower()
        if answer == "q":
            raise QuitMenu()
        if answer in ("", "n", "no"):
            return
        if answer in ("y", "yes"):
            _apply_clean_reports(ui, to_delete)
            return
        if answer in ("a", "always"):
            try:
                config.set_clean_reports_always(True)
            except config.ControllerConfigError as exc:
                ui.say(f"Error: {exc}")
                return
            ui.say("Saved CLEAN_REPORTS_ALWAYS=1 in .env.")
            _apply_clean_reports(ui, to_delete)
            return
        ui.say("Enter y, n, a, or q to quit.")


def form_buildings(ui):
    controllers = require_controllers(ui)
    choice = ui.choose("Buildings", ["Export", "Apply"], allow_back=True)
    if choice == 0:
        output = ui.text("Output CSV", "buildings_current.csv")
        args = ["export", "-o", output]
        args.extend(controller_args(ui, controllers, allow_all=False))
        return args

    path = ui.existing_file("Input CSV", required=True)
    selected = ui.choose_many(
        "Apply options",
        [
            "Commit (write updates)",
            "Force (send even when nothing changed)",
            "Do not wait for each task",
        ],
        empty_means="none",
        minimum=0,
        allow_back=True,
    )
    args = ["apply", "-i", path]
    if "Commit (write updates)" in selected:
        args.append("--commit")
    if "Force (send even when nothing changed)" in selected:
        args.append("--force")
    if "Do not wait for each task" in selected:
        args.append("--no-wait")
    ctrl = controller_args(ui, controllers, allow_all=False)
    args.extend(ctrl)
    if "--commit" in args:
        if len(controllers) == 1:
            name = controllers[0].name
        else:
            name = ctrl[-1]
        message = f"This will update sites on {name}. Continue?"
        if not ui.confirm(message, only_y=True):
            ui.say("Not started.")
            raise Cancelled()
    return args


def audit_baseline_controller(ui, controllers):
    """Name of the reference controller. Comparing needs at least two."""
    if len(controllers) < 2:
        ui.say(
            "Error: Controller audit needs at least two controllers in controllers.env "
            "(see controllers.env.example)."
        )
        raise Cancelled()
    names = [controller.name for controller in controllers]
    return names[ui.choose("Baseline controller (the reference)", names, allow_back=True)]


AUDIT_SCOPE_SETTINGS = 0
AUDIT_SCOPE_TEMPLATES = 1
AUDIT_SCOPE_ALL = 2

AUDIT_SCOPE_LABELS = (
    "Settings only",
    "Templates only",
    "Settings and templates",
)


def audit_scope_choice(ui):
    """Settings, templates, or both. Returns one of the AUDIT_SCOPE_* indexes."""
    return ui.choose("What to audit", list(AUDIT_SCOPE_LABELS), allow_back=True)


def apply_audit_scope(args, scope):
    """Append --templates or --templates-only for the chosen scope."""
    if scope == AUDIT_SCOPE_TEMPLATES:
        args.append("--templates-only")
    elif scope == AUDIT_SCOPE_ALL:
        args.append("--templates")


def run_compare_controllers(ui):
    controllers = require_controllers(ui)
    baseline = audit_baseline_controller(ui, controllers)
    scope = audit_scope_choice(ui)
    args = ["--baseline-controller", baseline, "--all"]
    apply_audit_scope(args, scope)
    if scope != AUDIT_SCOPE_SETTINGS:
        args.extend(template_project_args(ui, controllers, optional=False))
    return args


def audit_list_args(ui):
    """The --list-* options only print what an audit checks, so they need no controller."""
    if ui.confirm("Only list the settings the audit checks, then exit?"):
        args = ["--list-settings"]
    else:
        return None
    config_file = ui.existing_file("Config file (JSON)", required=False)
    if config_file:
        args.extend(["--config", config_file])
    return args


def audit_pacing_args(ui):
    """--delay, --retries and --timeout; left at their defaults the config file's values apply."""
    args = []
    delay = ui.number("Seconds between requests", audit_engine.DEFAULT_DELAY, kind=float, low=0)
    if _changed(delay, audit_engine.DEFAULT_DELAY):
        args.extend(["--delay", format_num(delay)])
    retries = ui.number("Retries per request", audit_engine.DEFAULT_RETRIES, kind=int, low=0)
    if _changed(retries, audit_engine.DEFAULT_RETRIES):
        args.extend(["--retries", str(retries)])
    timeout = ui.number(
        "Timeout seconds per request", audit_engine.DEFAULT_TIMEOUT, kind=float, positive=True
    )
    if _changed(timeout, audit_engine.DEFAULT_TIMEOUT):
        args.extend(["--timeout", format_num(timeout)])
    return args


def form_compare_controllers(ui):
    listing = audit_list_args(ui)
    if listing:
        return listing
    controllers = require_controllers(ui)
    baseline = audit_baseline_controller(ui, controllers)
    others = [c.name for c in controllers if c.name != baseline]
    args = ["--baseline-controller", baseline]

    choice = ui.choose(
        f"Controllers to compare with {baseline}",
        ["All other controllers", "Choose controllers"],
        allow_back=True,
    )
    if choice == 0:
        args.append("--all")
    else:
        picked = ui.choose_many(
            "Select controllers", others, empty_means="none", minimum=1, allow_back=True
        )
        for name in picked:
            args.extend(["--controller", name])

    config_file = ui.existing_file("Config file (JSON)", required=False)
    if config_file:
        args.extend(["--config", config_file])

    scope = audit_scope_choice(ui)
    apply_audit_scope(args, scope)
    if scope != AUDIT_SCOPE_SETTINGS:
        pair_renames = ui.confirm(
            "Also compare the content of templates that look renamed?",
            default_yes=True,
        )
        args.extend(template_project_args(ui, controllers, optional=bool(config_file)))
        lines = ui.number("Longest diff kept per template (lines)", 40, kind=int, low=1)
        if lines != 40:
            args.extend(["--max-diff-lines", str(lines)])
        if pair_renames:
            args.append("--pair-renames")

    args.extend(audit_pacing_args(ui))
    output = ui.optional("Output base name", "controller_audit_TIMESTAMP")
    if output:
        args.extend(["-o", output])
    return args


def template_project_args(ui, controllers, *, optional):
    """
    --project flags. A project is required unless every controller sets
    TEMPLATE_PROJECT in controllers.env (or the config file names the projects),
    in which case a blank answer keeps those.
    """
    lacking = [c.name for c in controllers if not c.template_project]
    if lacking and not optional:
        ui.say(f"No TEMPLATE_PROJECT in controllers.env for: {', '.join(lacking)}.")
    if optional:
        default = "from the config file or TEMPLATE_PROJECT"
    else:
        default = "TEMPLATE_PROJECT of each controller" if not lacking else "required"
    while True:
        names = ui.lines("Template project name(s) (valid names, one per line)", default)
        if names or optional or not lacking:
            break
        ui.say("A project name is required.")
    args = []
    for name in names:
        args.extend(["--project", name])
    return args


def run_site_audit(ui):
    controllers = require_controllers(ui)
    baseline = ui.required("Baseline site (full name or id)")
    args = ["--baseline", baseline]
    args.extend(controller_args(ui, controllers, allow_all=True))
    return args


def form_site_audit(ui):
    listing = audit_list_args(ui)
    if listing:
        return listing
    controllers = require_controllers(ui)
    config_file = ui.existing_file("Config file (JSON)", required=False)
    if config_file:
        baseline = ui.optional("Baseline site (full name or id)", "from the config file")
    else:
        baseline = ui.required("Baseline site (full name or id)")
    args = []
    if baseline:
        args.extend(["--baseline", baseline])
    if config_file:
        args.extend(["--config", config_file])

    for pattern in ui.lines("Sites to audit (full name, id or glob such as Global/Area/*)", "every site"):
        args.extend(["--site", pattern])
    types = ui.choose_many(
        "Site types",
        list(SITE_TYPES),
        empty_means="all",
        minimum=1,
        allow_back=True,
    )
    if types != list(SITE_TYPES):
        for kind in types:
            args.extend(["--type", kind])

    args.extend(audit_pacing_args(ui))
    output = ui.optional("Output base name", "site_audit_TIMESTAMP")
    if output:
        args.extend(["-o", output])
    args.extend(controller_args(ui, controllers, allow_all=True))
    return args


TOOLS = (
    {
        "title": "Run commands",
        "module": "run_commands",
        "script": "run_commands.py",
        "summary": "Run read-only CLI commands on devices and export the results.",
        "view": (
            "Run read-only CLI commands on devices and export the results.",
            "commands — one per line (default: show version, show inventory).",
            "commands file — optional text file. May be combined with typed commands.",
            "Leaving commands empty uses the defaults, unless a commands file is set.",
            "output — base file name (default: dnac_inventory_TIMESTAMP).",
            "batch size — devices per command-runner batch (default: 20).",
            "timeout — seconds to wait for each task (default: 180).",
            "retry — retry failed devices (default), or do not retry.",
            "resync wait — seconds after inventory resync (default: 15). Asked only when retrying.",
            "max retries — extra rounds after the first run (default: 1). Asked only when retrying.",
            LOCATION_HELP,
        ),
        "run": run_read_only,
        "advanced": form_commands,
    },
    {
        "title": "CDP / ISIS check",
        "module": "check_cdp_isis",
        "script": "check_cdp_isis.py",
        "summary": "Flag in-scope CDP peers that have no matching ISIS neighbor.",
        "view": (
            "Flag in-scope CDP peers that have no matching ISIS neighbor.",
            "markers — hostname role markers to include (default: built-in set). Extra markers are a text line.",
            "output — base file name (default: cdp_isis_gaps_TIMESTAMP).",
            "batch size — devices per command-runner batch (default: 20).",
            "timeout — seconds to wait for each task (default: 180).",
            "retry — retry failed devices (default), or do not retry.",
            "resync wait — seconds after inventory resync (default: 15). Asked only when retrying.",
            "max retries — extra rounds after the first run (default: 1). Asked only when retrying.",
            LOCATION_HELP,
        ),
        "run": run_read_only,
        "advanced": form_cdp,
    },
    {
        "title": "Uplink redundancy",
        "module": "check_redundancy",
        "script": "check_redundancy.py",
        "summary": "Check role-aware uplink counts from CDP.",
        "view": (
            "Check role-aware uplink counts from CDP.",
            "markers — hostname role markers to audit (default: built-in set). Extra markers are a text line.",
            "minimum uplinks — qualifying uplink peers required (default: 2).",
            "output — base file name (default: redundancy_TIMESTAMP).",
            "batch size — devices per command-runner batch (default: 20).",
            "timeout — seconds to wait for each task (default: 180).",
            "retry — retry failed devices (default), or do not retry.",
            "resync wait — seconds after inventory resync (default: 15). Asked only when retrying.",
            "max retries — extra rounds after the first run (default: 1). Asked only when retrying.",
            LOCATION_HELP,
        ),
        "run": run_read_only,
        "advanced": form_redundancy,
    },
    {
        "title": "Power report",
        "module": "power_report",
        "script": "power_report.py",
        "summary": "Write the PoE report to Excel with model and PSU columns.",
        "view": (
            "Write the PoE report to Excel with model and PSU columns.",
            "site — report location scope (default: Global).",
            "timeout — seconds to wait for the report (default: 600).",
            "output — base file name (default: switch_power_TIMESTAMP).",
            LOCATION_HELP,
        ),
        "run": run_read_only,
        "advanced": form_power,
    },
    {
        "title": "Buildings",
        "module": "update_buildings",
        "script": "update_buildings.py",
        "summary": "Export building address and GPS, or apply a CSV.",
        "view": (
            "Export building address and GPS, or apply a CSV.",
            "Run exports to buildings_current.csv.",
            "Advanced chooses Export or Apply. Apply needs a CSV, so it is not on Run.",
            "export output — CSV path (default: buildings_current.csv).",
            "apply input — CSV of corrections (required).",
            "Commit — write updates. Off by default. Checking it asks before anything is written.",
            "Force — send updates even when no field changes (default: off).",
            "Do not wait — skip polling each update task (default: off).",
            "location — one NAME from controllers.env. This tool does not run every location.",
        ),
        "run": run_buildings,
        "advanced": form_buildings,
    },
    {
        "title": "Get token",
        "module": "get_token",
        "script": "get_token.py",
        "summary": "Log in and print the token.",
        "view": (
            "Log in and print the token.",
            "The token is printed.",
            LOCATION_HELP,
        ),
        "run": run_read_only,
        "advanced": run_read_only,
    },
    {
        "title": "Controller audit",
        "module": "settings_audit",
        "script": "settings_audit.py",
        "summary": "Compare Global-level settings of separate controllers with a baseline controller.",
        "view": (
            "Compare Global-level settings of separate controllers with a baseline controller. Read-only; writes Excel. Same as cct-settings-audit. Scope chooses settings, CLI templates, or both.",
            "baseline controller — the reference, a NAME from controllers.env (required). Needs two or more controllers.",
            "controllers — All other controllers, or a checklist (Advanced). Run compares with all of them.",
            "scope — Settings only, Templates only, or Settings and templates.",
            "Deployment specific settings (NTP, AAA, DNS, DHCP, banner, ...) only need to be set; on/off and fixed settings must match the baseline.",
            "config file — optional JSON with rule overrides, template_projects, template_naming and template_ignore (Advanced). See audit.example.json.",
            "CLI templates — compares the templates of one Template Programmer project with the baseline controller: templates missing or extra, and content differences (latest committed version; site code and IP addresses ignored, ACL entries and secret values compared by presence only, with trailing dates on ACL names stripped; see template_ignore in the config file). Flagging names that contain the site code (the controller's 4-letter NAME) is opt-in via template_naming in the config file (off by default). Asks for the project name(s); a blank answer uses TEMPLATE_PROJECT from controllers.env. Templates that only one side has are listed as possible renames when their bodies are identical or their names are nearly the same once site codes and a trailing date/version suffix are removed (still counted as missing and extra); Advanced can set the diff length and, by default, also compare the content of those pairs.",
            "pacing — seconds between requests, retries and timeout per request (Advanced).",
            "list only — Advanced can print the settings checked without contacting a controller.",
            "output — base file name (default: controller_audit_TIMESTAMP).",
        ),
        "run": run_compare_controllers,
        "advanced": form_compare_controllers,
    },
    {
        "title": "Site audit",
        "module": "site_audit",
        "script": "site_audit.py",
        "summary": "Compare the sites of one controller with a baseline site.",
        "view": (
            "Compare the sites of one controller with a baseline site. Read-only; writes Excel. Same as cct-site-audit. To compare controllers use Controller audit.",
            "baseline site — full name (Global/Area/Site) or id (required unless the config file sets one).",
            "config file — optional JSON with rule overrides, baseline and site filters (Advanced).",
            "sites — full names, ids or globs, one per line (default: every site).",
            "site types — area, building, floor (default: all).",
            "pacing — seconds between requests, retries and timeout per request (Advanced).",
            "list only — Advanced can print the settings checked without contacting a controller.",
            "output — base file name (default: site_audit_TIMESTAMP).",
            LOCATION_HELP,
        ),
        "run": run_site_audit,
        "advanced": form_site_audit,
    },
    {
        "title": "Clean old reports",
        "module": "cleanup_reports",
        "script": "cleanup_reports.py",
        "summary": "List or delete locally generated report files older than a retention window.",
        "view": (
            "List or delete locally generated Excel/CSV report files older than a retention window.",
            "Applies to timestamped reports from every tool (inventory, checks, power, audits), not only the controller audit.",
            "Files are grouped by family (basename with the timestamp removed; location / site-code prefixes stay). At least one copy of each family is kept.",
            "The menu also offers this cleanup at start (y/n/a; a saves CLEAN_REPORTS_ALWAYS=1 in .env). Use this entry for a manual run with parameters, or to clear always-clean.",
            "Run is a dry run (lists what would be removed). Advanced can set the retention days, directory and --apply.",
            "days — delete files older than this many days (default: 30).",
            "directory — folder to scan (default: current working directory).",
            "apply — permanently delete eligible files (off by default; asks before deleting).",
        ),
        "run": run_cleanup_reports,
        "advanced": form_cleanup_reports,
    },
)


def default_runner(module_name, argv):
    module = importlib.import_module(module_name)
    result = module.main(list(argv))
    if result is None:
        return 0
    return int(result)


def launch(ui, tool, argv, runner, *, confirm):
    """Print the command, optionally confirm, then call the tool. True if it ran."""
    ui.say("")
    ui.say(format_command(tool["script"], argv))
    if confirm and not ui.confirm("Run this?", default_yes=True):
        ui.say("Not started.")
        return False
    try:
        code = runner(tool["module"], argv)
        if code is None:
            code = 0
        code = int(code)
    except Exception as exc:
        ui.say(f"Error: {exc}")
        code = 1
    ui.say(f"Exit code: {code}")
    ui.pause()
    return True


def tool_session(ui, tool, runner):
    while True:
        try:
            index = ui.choose(
                f"{tool['title']} — {tool['summary']}",
                ["Run", "View options", "Advanced"],
                allow_back=True,
            )
        except Cancelled:
            return
        if index == 1:
            ui.say("")
            ui.say("Options")
            for line in tool["view"]:
                ui.say(line)
            continue
        try:
            argv = tool["advanced" if index == 2 else "run"](ui)
        except Cancelled:
            continue
        if launch(ui, tool, argv, runner, confirm=(index == 2)):
            return


def interact(ui, runner):
    titles = [tool["title"] for tool in TOOLS]
    while True:
        try:
            index = ui.choose("Catalyst Center Tools", titles)
        except QuitMenu:
            return 0
        tool_session(ui, TOOLS[index], runner)


def run_menu(input_fn=None, output_fn=None, runner=None, *, auto_clean=True):
    """Prompt until the operator quits. Returns 0."""
    ui = Prompter(input_fn=input_fn, output_fn=output_fn)
    run = runner or default_runner
    try:
        if auto_clean:
            maybe_auto_clean_reports(ui)
        return interact(ui, run)
    except QuitMenu:
        return 0


def build_parser():
    parser = argparse.ArgumentParser(
        description="Interactive menu for the Catalyst Center tools.",
    )
    app_version.add_version_argument(parser)
    return parser


def main(argv=None):
    """Open the menu. Direct script CLIs are unchanged."""
    build_parser().parse_args(argv)
    return run_menu()


if __name__ == "__main__":
    sys.exit(main() or 0)
