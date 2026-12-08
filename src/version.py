"""Build version tracking and "is this the latest?" check against GitHub.

The build's identity is the git commit SHA it was built from (a hash of the
entire source tree). build.bat records it into src/_build_info.py, which gets
bundled by PyInstaller. When running from source, it is read from git directly.

At startup the app asks GitHub's public API for the latest commit on the
default branch and compares. No auth needed since the repo is public.
"""

import json
import os
import subprocess
import urllib.error
import urllib.request

GITHUB_REPO = "AviatorTrevor/DollaDollaBill"
GITHUB_BRANCH = "master"
GITHUB_URL = f"https://github.com/{GITHUB_REPO}"
_API = f"https://api.github.com/repos/{GITHUB_REPO}"
_TIMEOUT_SEC = 5


def _git(*args):
    repo_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = subprocess.run(
        ["git", *args], cwd=repo_dir, capture_output=True, text=True, timeout=5,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip())
    return out.stdout.strip()


def get_build_info():
    """Return (commit_sha, dirty) for the code that is running, or (None, False)."""
    try:
        from src import _build_info
        return _build_info.BUILD_COMMIT, _build_info.BUILD_DIRTY
    except ImportError:
        pass
    try:
        sha = _git("rev-parse", "HEAD")
        dirty = bool(_git("status", "--porcelain", "--untracked-files=no"))
        return sha, dirty
    except Exception:
        return None, False


def _get_json(url):
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "DollaDollaBill-update-check",
    })
    with urllib.request.urlopen(req, timeout=_TIMEOUT_SEC) as resp:
        return json.load(resp)


def check_for_update():
    """Compare the running build to the latest commit on GitHub.

    Returns None if up to date or if the check couldn't be done (offline,
    rate-limited, unknown build). Otherwise returns a dict describing the
    mismatch, suitable for showing to the user.
    """
    local_sha, dirty = get_build_info()
    if not local_sha:
        return None

    try:
        latest = _get_json(f"{_API}/commits/{GITHUB_BRANCH}")
        latest_sha = latest["sha"]
        latest_date = latest["commit"]["committer"]["date"][:10]
        latest_msg = latest["commit"]["message"].splitlines()[0]
    except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
        print(f"Update check skipped: {e}")
        return None

    if latest_sha == local_sha and not dirty:
        return None

    info = {
        "local_sha": local_sha,
        "latest_sha": latest_sha,
        "latest_date": latest_date,
        "latest_msg": latest_msg,
        "dirty": dirty,
        "behind_by": None,
        "ahead_by": None,
        "on_github": True,
    }
    if latest_sha != local_sha:
        try:
            cmp = _get_json(f"{_API}/compare/{local_sha}...{latest_sha}")
            info["behind_by"] = cmp.get("ahead_by")
            info["ahead_by"] = cmp.get("behind_by")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                info["on_github"] = False
        except (urllib.error.URLError, OSError, ValueError):
            pass
        # Local build is strictly newer than GitHub (e.g. unpushed commits that
        # GitHub somehow knows about) -- nothing newer to install.
        if info["behind_by"] == 0 and not dirty:
            return None
    return info


def format_update_message(info):
    local = info["local_sha"][:7]
    latest = info["latest_sha"][:7]
    lines = []
    if info["local_sha"] != info["latest_sha"]:
        if info["behind_by"]:
            n = info["behind_by"]
            lines.append(f"This copy of DollaDollaBill is {n} commit{'s' if n != 1 else ''} "
                         f"behind the latest version on GitHub.")
        elif not info["on_github"]:
            lines.append("This copy of DollaDollaBill was built from a commit that "
                         "isn't on GitHub (unpushed or local-only changes).")
        else:
            lines.append("This copy of DollaDollaBill doesn't match the latest version on GitHub.")
    if info["dirty"]:
        lines.append("It was built with uncommitted local changes.")
    lines.append("")
    lines.append(f"Running:  {local}{' (modified)' if info['dirty'] else ''}")
    lines.append(f"Latest:   {latest}  ({info['latest_date']})")
    msg = info["latest_msg"]
    if len(msg) > 55:
        msg = msg[:52].rstrip() + "..."
    lines.append(f"          {msg}")
    return "\n".join(lines)
