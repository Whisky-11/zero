"""gate.py — decide ALLOW / CONFIRM / DENY for every tool call Zero makes.

Model: Bash defaults to CONFIRM. It is ALLOWed only when *every* command in the
line (split on ; && || | & and newlines, recursing into `bash -c` / `sh -c` and
into command substitutions) is on a small read-only allowlist and the line has
no output redirection, command substitution, background job or sudo. A built-in
DENY list covers secrets, pipe-to-interpreter, recursive deletes of / or home,
disk tools and power commands. config.toml's confirm/never patterns stay as an
extra layer, matched on whitespace-normalised text (tabs/newlines → one space).

Anything the lexer cannot reason about (unknown command, interpreter -c code,
eval, substitution) falls to CONFIRM — never ALLOW.
"""
from __future__ import annotations

import os
import re

ALLOW, CONFIRM, DENY = "allow", "confirm", "deny"
_RANK = {ALLOW: 0, CONFIRM: 1, DENY: 2}

# Tools that never mutate → allow (subject to the secret-path check below).
# NOTE: WebFetch/WebSearch stay allowed, but fetched page content can try to steer
# later tool calls (prompt injection). That is one reason Bash now defaults to
# CONFIRM and every write tool confirms: a steered command still has to be
# approved out loud, and secret reads are refused outright.
_SAFE_TOOLS = {"Read", "Glob", "Grep", "WebFetch", "WebSearch",
               "mcp__memory__recall", "mcp__memory__remember"}
# tools that always mutate → at least confirm
_MUTATING_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
# the only tools usable in demo mode (also enforced on the SDK options)
DEMO_TOOLS = frozenset({"Read", "Glob", "Grep", "WebSearch"})
# tool_input keys that hold paths (content/old_string/new_string are NOT checked,
# so writing a README that *mentions* .env is fine; Grep's regex isn't a path)
_PATH_KEYS = {"Glob": ("pattern", "path"), "Grep": ("path", "glob")}
_DEFAULT_PATH_KEYS = ("file_path", "path", "notebook_path")


def _worst(*decisions: str) -> str:
    return max(decisions, key=lambda d: _RANK[d]) if decisions else ALLOW


def _norm(s: str) -> str:
    """Collapse all whitespace (spaces, tabs, newlines) to single spaces."""
    return re.sub(r"\s+", " ", s).strip()


def _text(tool_input: dict) -> str:
    return " ".join(str(v) for v in tool_input.values())


# ---------------------------------------------------------------------------
# Secrets: paths Zero must never read or write through any tool
# ---------------------------------------------------------------------------
# A secret component must start a path (or follow / \ quote = : @ < > ( ,).
# Whitespace is deliberately NOT a boundary so a commit message like
# "ignore .env files" is not mistaken for reading .env.
_SECRET_RE = re.compile(
    r"""(?ix)
    (?:^|[/\\'"=:@<>(,])
    (?:
        \.ssh | \.aws | \.gnupg | \.netrc | \.pgpass | \.git-credentials
      | \.docker[/\\]config\.json | \.kube[/\\]config | \.npmrc | \.pypirc
      | \.config[/\\]gh | \.config[/\\]gcloud | \.azure
      | \.env(?!\.(?:example|sample|template|dist)\b)(?:\.[\w-]+)*
      | id_rsa | id_ed25519 | id_ecdsa | id_dsa
      | Keychains | [\w-]*\.keychain(?:-db)?
    )
    (?=$|[/\\'"),;|&>\s])
    """)
# macOS keychain CLI / Windows credential manager
_SECRET_CMD_RE = re.compile(
    r"(?i)\bsecurity\s+(?:find-(?:generic|internet)-password|dump-keychain|export)\b"
    r"|\bcmdkey\s+/list\b|\bGet-StoredCredential\b")


def touches_secret(text: str) -> bool:
    return bool(_SECRET_RE.search(text) or _SECRET_CMD_RE.search(_norm(text)))


# ---------------------------------------------------------------------------
# Shell lexer — quotes, escapes, comments, operators, redirections, substitution
# ---------------------------------------------------------------------------
_SUBST = "\x00SUBST\x00"     # placeholder for $(...) / `...` the outer shell expands
_PSUB = "\x00PSUB\x00"       # placeholder for <(...) / >(...)
_HARMLESS_REDIRECT_TARGETS = {"/dev/null", "&1", "&2", "&-", "NUL", "nul"}


class _Lexed:
    def __init__(self) -> None:
        self.commands: list[list[str]] = []   # argv per simple command
        self.piped_in: list[bool] = []        # was this command fed by a pipe?
        self.redirect = False                 # output/input redirection present
        self.subst = False                    # any substitution present
        self.inner: list[str] = []            # substitution bodies (recursed)
        self.background = False


def _read_balanced(s: str, i: int) -> tuple[str, int]:
    """s[i] is just after an opening '('. Return (body, index after ')')."""
    depth, j, q = 1, i, None
    while j < len(s):
        ch = s[j]
        if q:
            if ch == "\\" and q == '"':
                j += 2; continue
            if ch == q:
                q = None
        elif ch in ("'", '"'):
            q = ch
        elif ch == "\\":
            j += 2; continue
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return s[i:j], j + 1
        j += 1
    return s[i:], len(s)


def _lex(cmd: str) -> _Lexed:
    out = _Lexed()
    words: list[str] = []
    cur: list[str] = []
    state = {"have": False, "piped": False, "redir": False}
    i, n = 0, len(cmd)

    def end_word():
        nonlocal cur
        if state["have"]:
            w = "".join(cur)
            if state["redir"]:
                if w not in _HARMLESS_REDIRECT_TARGETS:
                    out.redirect = True
                state["redir"] = False
            else:
                words.append(w)
        cur = []
        state["have"] = False

    def end_cmd(next_piped: bool):
        nonlocal words
        end_word()
        if words:
            out.commands.append(words)
            out.piped_in.append(state["piped"])
        words = []
        state["piped"] = next_piped

    def subst_body(body: str, marker: str):
        out.subst = True
        out.inner.append(body)
        cur.append(marker)
        state["have"] = True

    while i < n:
        ch = cmd[i]
        if ch == "\\":
            if i + 1 < n and cmd[i + 1] == "\n":
                i += 2; continue                    # line continuation
            if i + 1 < n:
                cur.append(cmd[i + 1]); state["have"] = True
            i += 2; continue
        if ch == "'":
            j = cmd.find("'", i + 1)
            j = n if j == -1 else j
            cur.append(cmd[i + 1:j]); state["have"] = True
            i = j + 1; continue
        if ch == '"':
            j = i + 1
            while j < n and cmd[j] != '"':
                if cmd[j] == "\\" and j + 1 < n:
                    cur.append(cmd[j + 1]); j += 2; continue
                if cmd[j] == "`":
                    k = cmd.find("`", j + 1)
                    k = n if k == -1 else k
                    subst_body(cmd[j + 1:k], _SUBST); j = k + 1; continue
                if cmd.startswith("$(", j):
                    body, j = _read_balanced(cmd, j + 2)
                    subst_body(body, _SUBST); continue
                cur.append(cmd[j]); j += 1
            state["have"] = True
            i = j + 1; continue
        if ch == "`":
            k = cmd.find("`", i + 1)
            k = n if k == -1 else k
            subst_body(cmd[i + 1:k], _SUBST)
            i = k + 1; continue
        if cmd.startswith("$(", i):
            body, i = _read_balanced(cmd, i + 2)
            subst_body(body, _SUBST); continue
        if ch in "<>" and i + 1 < n and cmd[i + 1] == "(":
            body, i = _read_balanced(cmd, i + 2)
            subst_body(body, _PSUB); continue
        if ch in " \t\r\f\v":
            end_word(); i += 1; continue
        if ch == "#" and not state["have"]:
            j = cmd.find("\n", i)
            i = n if j == -1 else j
            continue
        if ch in "\n;":
            end_cmd(False); i += 1; continue
        if ch == "&":
            if cmd.startswith("&&", i):
                end_cmd(False); i += 2; continue
            if cmd.startswith("&>", i):
                end_word(); state["redir"] = True
                i += 3 if cmd.startswith("&>>", i) else 2; continue
            out.background = True
            end_cmd(False); i += 1; continue
        if ch == "|":
            if cmd.startswith("||", i):
                end_cmd(False); i += 2; continue
            end_cmd(True); i += 2 if cmd.startswith("|&", i) else 1; continue
        if ch in "<>":
            if state["have"] and "".join(cur).isdigit():
                cur.clear(); state["have"] = False      # fd prefix: 2> / 1>>
            else:
                end_word()
            if ch == "<":
                out.redirect = True                     # input redirect / heredoc
                while i < n and cmd[i] == "<":
                    i += 1
                state["redir"] = True; continue
            j = i + 1
            if j < n and cmd[j] in ">|":
                j += 1
            if j < n and cmd[j] == "&":                 # >&1 / 2>&- fd duplication
                k = j + 1
                while k < n and (cmd[k].isdigit() or cmd[k] == "-"):
                    k += 1
                if cmd[j:k] not in _HARMLESS_REDIRECT_TARGETS:
                    out.redirect = True
                i = k; continue
            state["redir"] = True
            i = j; continue
        cur.append(ch); state["have"] = True; i += 1
    end_cmd(False)
    if state["redir"]:
        out.redirect = True
    return out


# ---------------------------------------------------------------------------
# Command classification
# ---------------------------------------------------------------------------
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh", "ash"}
_INTERPRETERS = _SHELLS | {
    "python", "python2", "python3", "py", "pypy", "pypy3", "perl", "ruby", "node",
    "deno", "bun", "php", "lua", "tclsh", "pwsh", "powershell", "osascript", "cmd",
    "eval", "source", ".", "awk", "gawk", "mawk", "busybox", "iex",
    "invoke-expression"}
# wrappers that run another command: strip, classify the inner, never ALLOW
_WRAPPERS = {"sudo", "doas", "su", "env", "nohup", "time", "command", "exec",
             "nice", "ionice", "timeout", "stdbuf", "xargs", "watch", "caffeinate",
             "builtin", "chroot", "runas", "gsudo", "setsid", "unbuffer"}
_PRIV = {"sudo", "doas", "su", "runas", "gsudo", "chroot"}
# wrapper options that consume the next word
_WRAPPER_VALUE_OPTS = {
    "sudo": {"-u", "-g", "-p", "-U", "-C", "-h", "-r", "-t", "-D", "-R", "-T"},
    "doas": {"-u", "-C"}, "env": {"-u", "-C", "-S"}, "timeout": {"-s", "-k"},
    "nice": {"-n"}, "ionice": {"-c", "-n", "-p"}, "stdbuf": {"-i", "-o", "-e"},
    "xargs": {"-I", "-L", "-n", "-P", "-s", "-d", "-E", "-a"}, "watch": {"-n"},
    "su": {"-s", "-g", "-G"}}
_POWER = {"shutdown", "reboot", "halt", "poweroff", "stop-computer",
          "restart-computer", "shutdown.exe"}
_DISK = {"mkfs", "fdisk", "sfdisk", "gdisk", "cfdisk", "parted", "wipefs",
         "diskpart", "format", "format-volume", "clear-disk", "newfs", "blkdiscard"}
_DELETERS = {"rm", "rmdir", "remove-item", "rd", "del", "erase", "unlink", "srm",
             "shred", "trash"}
_FETCHERS = {"curl", "wget", "fetch", "invoke-webrequest", "iwr", "irm",
             "invoke-restmethod", "nc", "ncat", "aria2c"}
_CONTENT_READERS = {"cat", "head", "tail", "wc"}

_HOME = os.path.expanduser("~")
_CRITICAL = {
    "/", "~", "$HOME", "${HOME}", _HOME, "/bin", "/boot", "/dev", "/etc", "/home",
    "/lib", "/opt", "/root", "/sbin", "/usr", "/var", "/System", "/Library",
    "/Applications", "/Users", "C:", "C:\\", "C:/", "%USERPROFILE%",
    "$env:USERPROFILE", "~/Documents", "~/Desktop", "~/Library", "~/.config"}
_CRITICAL_EXPANDED = {os.path.expanduser(c) for c in _CRITICAL}


def _is_critical(path: str) -> bool:
    p = path.strip()
    for suffix in ("/*", "/.*", "\\*", "/", "\\"):
        while len(p) > 1 and p.endswith(suffix):
            p = p[: -len(suffix)] or "/"
    if p in ("", "/"):
        return True
    expanded = os.path.expanduser(p.replace("${HOME}", "~").replace("$HOME", "~"))
    return p in _CRITICAL or expanded in _CRITICAL_EXPANDED or expanded.rstrip("/") == _HOME


def _git_ok(argv: list[str]) -> bool:
    if len(argv) < 2:
        return False
    sub, rest = argv[1], argv[2:]
    # also rejects `git -c core.pager=… log` / `git -C dir …` (argv[1] is an option)
    if sub not in {"status", "log", "diff", "show", "branch"}:
        return False
    if sub == "branch":
        ok = {"-a", "-r", "-v", "-vv", "--list", "--all", "--remotes",
              "--show-current", "--verbose", "--no-color"}
        return all(a in ok for a in rest)
    # --output writes a file; --ext-diff/--textconv run configured programs
    return not any(a.startswith(("--output", "--ext-diff", "--textconv")) for a in rest)


def _readonly(argv: list[str]) -> bool:
    name = os.path.basename(argv[0])
    args = argv[1:]
    if name in {"ls", "pwd", "date", "whoami", "which", "uname", "echo"}:
        return True
    if name in _CONTENT_READERS:
        # no globs / variables / substitutions: they could expand to a secret path
        return not any(ch in a for a in args for ch in "*?[$\x00")
    if name == "git":
        return _git_ok(argv)
    return False


def _strip_wrappers(argv: list[str]) -> tuple[list[str], bool, bool, str | None]:
    """Remove leading VAR=val assignments and wrappers (sudo, env, timeout, ...).
    Returns (inner argv, wrapped, privileged, su_c_string)."""
    wrapped = priv = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", a):
            wrapped = True; i += 1; continue
        base = os.path.basename(a).lower()
        if base not in _WRAPPERS:
            break
        wrapped = True
        priv |= base in _PRIV
        i += 1
        while i < len(argv):
            t = argv[i]
            if base == "su" and t == "-c" and i + 1 < len(argv):
                return [], wrapped, priv, argv[i + 1]
            if t == "--":
                i += 1; break
            if t.startswith("-"):
                i += 2 if t in _WRAPPER_VALUE_OPTS.get(base, ()) else 1
                continue
            if re.fullmatch(r"[\d.]+[smhd]?", t) or re.match(r"^[A-Za-z_]\w*=", t):
                i += 1; continue                 # timeout 5 / nice 10 / env X=1
            if base in {"su", "runas"} and i + 1 < len(argv):
                i += 1; continue                 # su <user>
            break
    return argv[i:], wrapped, priv, None


def _classify_argv(argv: list[str], piped_in: bool, depth: int) -> str:
    inner, wrapped, priv, su_c = _strip_wrappers(argv)
    if su_c is not None:
        return _worst(_classify_bash(su_c, depth + 1), CONFIRM)
    if not inner:
        return CONFIRM if wrapped else ALLOW
    name = os.path.basename(inner[0]).lower()
    args = inner[1:]

    # --- DENY: power, disk ------------------------------------------------------
    if name in _POWER:
        return DENY
    if name == "init" and args[:1] in (["0"], ["6"]):
        return DENY
    if name in {"systemctl", "loginctl"} and any(
            a in {"poweroff", "reboot", "halt", "kexec"} for a in args):
        return DENY
    if name in _DISK or name.startswith(("mkfs.", "mkfs_", "newfs_")):
        return DENY
    if name == "dd" and any(a.startswith(("of=/dev/", "of=\\\\.\\")) for a in args):
        return DENY
    if name == "diskutil" and any(a.lower().startswith(
            ("erase", "partition", "zero", "randomdisk", "secureerase", "reformat"))
            for a in args):
        return DENY

    # --- DENY: running downloaded / dynamically generated code -----------------
    if piped_in and name in _INTERPRETERS:
        # curl … | sh, base64 -d | bash, … | python3. The json formatter idiom
        # (… | python3 -m json.tool) only confirms.
        if name.startswith("python") and args[:2] == ["-m", "json.tool"]:
            return CONFIRM
        return DENY
    if name in _INTERPRETERS and any(_PSUB in a or _SUBST in a for a in args):
        return DENY                         # bash <(curl …), eval "$(curl …)"

    # --- DENY: recursive deletes of / or home ---------------------------------
    if name in _DELETERS:
        recursive = any(
            a in ("--recursive", "--no-preserve-root") or a.lower() == "-recurse"
            or (a.startswith("-") and not a.startswith("--") and ("r" in a or "R" in a))
            or a.lower() == "/s"
            for a in args)
        targets = [a for a in args if not a.startswith("-") and a.lower() not in ("/s", "/q")]
        if "--no-preserve-root" in args or (recursive and any(_is_critical(t) for t in targets)):
            return DENY
    if name == "find":
        starts = []
        for a in args:
            if a.startswith("-") or a in {"(", ")", "!"}:
                break
            starts.append(a)
        destructive = "-delete" in args or any(
            os.path.basename(a) in _DELETERS for a in args)
        if destructive and (not starts or any(_is_critical(s) for s in starts)):
            return DENY if starts else CONFIRM
    if name in {"chmod", "chown", "chgrp"} and any(a in {"-R", "--recursive"} for a in args) \
            and any(_is_critical(a) for a in args if not a.startswith("-")):
        return DENY

    # --- recurse into `bash -c "…"` -------------------------------------------
    if name in _SHELLS and "-c" in args:
        idx = args.index("-c")
        if idx + 1 < len(args) and depth < 5:
            d = _classify_bash(args[idx + 1], depth + 1)
            return _worst(d, CONFIRM) if wrapped else d
        return CONFIRM

    # --- ALLOW only read-only commands, never under sudo/env/xargs/... ----------
    if wrapped:
        return CONFIRM
    return ALLOW if _readonly(inner) else CONFIRM


def _classify_bash(command: str, depth: int = 0) -> str:
    norm = _norm(command)
    if not norm:
        return CONFIRM
    if _SECRET_CMD_RE.search(norm) or ":(){" in norm.replace(" ", ""):
        return DENY
    lx = _lex(command)
    results = []
    for argv, piped in zip(lx.commands, lx.piped_in):
        # secret check on de-quoted / de-escaped words: cat ~/".ss""h"/id_rsa
        if any(_SECRET_RE.search(w) for w in argv):
            return DENY
        results.append(_classify_argv(argv, piped, depth))
    for body in lx.inner:
        results.append(_classify_bash(body, depth + 1) if depth < 5 else CONFIRM)
    if lx.subst or lx.redirect or lx.background:
        results.append(CONFIRM)
    if not lx.commands:
        results.append(CONFIRM)            # bare redirection like `> ~/.zshrc`
    return _worst(*results)


def classify_bash(command: str) -> str:
    """Built-in shell policy only (no config patterns)."""
    return _classify_bash(command)


def _pattern_hit(blob: str, patterns: list[str]) -> bool:
    """config.toml patterns: substring match on whitespace-normalised text.
    Single spaces in a pattern are kept, so "rm " still needs a following arg."""
    nb = _norm(blob) + " "
    return any(p.strip() and re.sub(r"\s+", " ", p) in nb for p in patterns)


def _path_values(tool_name: str, tool_input: dict) -> list[str]:
    keys = _PATH_KEYS.get(tool_name, _DEFAULT_PATH_KEYS)
    return [str(tool_input[k]) for k in keys if tool_input.get(k)]


def _demo_private(paths: list[str]) -> bool:
    """In demo mode, file tools may not look inside (or search above) private
    memory: ~/.claude, the vault/memory roots, the OS state dir, zero.db."""
    from zero.hud_api import ROOTS
    private = [os.path.realpath(os.path.expanduser(p)) for p in (
        "~/.claude", "~/.whisky-os-state", *ROOTS.values())]
    home = os.path.realpath(_HOME)
    for raw in paths:
        if re.search(r"(?i)(^|[/\\])(\.claude|\.whisky-os-state)([/\\]|$)|zero\.db", raw):
            return True
        p = os.path.realpath(os.path.expanduser(raw))
        for root in private:
            try:
                common = os.path.commonpath([root, p])
            except ValueError:              # different drives on Windows
                continue
            if common in (root, p):
                return True                 # inside private memory, or a search above it
        if os.path.commonpath([home, p]) == p:
            return True                     # home itself or any ancestor of it
    return False


def classify(tool_name: str, tool_input: dict,
             confirm_patterns: list[str], never_patterns: list[str],
             demo: bool = False) -> str:
    tool_input = tool_input or {}
    blob = _text(tool_input)
    if demo and tool_name not in DEMO_TOOLS:
        return DENY
    if tool_name == "Bash":
        # match patterns against what runs, not the tool's description/timeout
        cmd = str(tool_input.get("command", ""))
        if _pattern_hit(cmd, never_patterns):
            return DENY
        decision = classify_bash(cmd)
        if decision == ALLOW and _pattern_hit(cmd, confirm_patterns):
            decision = CONFIRM
        return decision
    if _pattern_hit(blob, never_patterns):
        return DENY
    paths = _path_values(tool_name, tool_input)
    if any(_SECRET_RE.search(p) for p in paths):
        return DENY
    if demo and _demo_private(paths):
        return DENY
    if tool_name in _SAFE_TOOLS:
        return ALLOW
    if tool_name in _MUTATING_TOOLS:
        return CONFIRM
    return CONFIRM              # unknown/other → conservative


def build_pretooluse_hook(cfg, confirm_aloud):
    """confirm_aloud(question:str)->bool : speak the question, listen for yes/no."""
    demo = bool(getattr(getattr(cfg, "demo", None), "enabled", False))
    name = getattr(getattr(cfg, "brain", None), "user_name", "") or ""

    async def hook(input_data, tool_use_id, context):
        if input_data.get("hook_event_name") != "PreToolUse":
            return {}
        tool_input = input_data.get("tool_input", {}) or {}
        decision = classify(input_data["tool_name"], tool_input,
                            cfg.gate.confirm_patterns, cfg.gate.never_patterns, demo=demo)
        if decision == ALLOW:
            return {}
        if decision == DENY:
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "Refused by Zero's safety gate."}}
        # CONFIRM → ask out loud
        shown = tool_input.get("command") if input_data["tool_name"] == "Bash" else None
        summary = _norm(str(shown) if shown else _text(tool_input))[:160]
        who = f", {name}" if name and not demo else ""
        ok = confirm_aloud(f"This will run: {summary}. Shall I proceed{who}?")
        if ok:
            return {}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                "permissionDecision": "deny", "permissionDecisionReason": "The user declined."}}
    return hook
