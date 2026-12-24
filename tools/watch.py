"""Desktop alerts about the tickers, from their status reports (PC only).

    tools/watch.sh              check now; a notification per new problem
    tools/watch.sh --print      just print the problems
    tools/watch.sh --install    check every morning at 9 (systemd user timer;
                                after a night off, at the next login)
    tools/watch.sh --remove     stop checking

Problems: no report for a day and a half, too hot, a look benched for
crashing, a look whose last two updates failed, effects reduced because the
Pi is too slow, and any other line of the health table the ticker itself
marked as bad (memory, scores, disk...). The health lines, the slowness and
the heat are looked up in every report of the last day, so a
good report from the night doesn't hide a bad evening. The same problem is
announced again only after a week; a ticker that's back online is mentioned once.
"""

import json
import os
import re
import subprocess
import sys
import time

import fleet

SILENT_H = 36
HOT_C = 78
AGAIN_S = 7 * 86400
LOOK_BACK_H = 30              # the evening and the after-reboot report, with room for a late one
OWN_ALERT = {"CPU temperature", "Hottest since yesterday", "Effects"}    # health lines with their own sentence below
STATE = os.path.expanduser("~/.local/state/sportsball-watch.json")
UNITS = os.path.expanduser("~/.config/systemd/user")
NAME = "sportsball-watch"


def hours_since(iso):
    return (time.time() - (time.mktime(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone)) / 3600


def health_rows(r):
    return r["health"] if isinstance(r.get("health"), list) else []


def when(r):
    """'Mon 21:34', in the ticker's own time zone."""
    return time.strftime("%a %H:%M", time.strptime(r["sent"][:19], "%Y-%m-%dT%H:%M:%S"))


def hottest(r):
    m = re.match(r"(\d+)", {k: v for k, v, _ok in health_rows(r)}.get("Hottest since yesterday", ""))
    return max(r.get("temp_c") or 0, float(m.group(1)) if m else 0)


def update_trouble(look):
    """The error if this look's last two updates both failed (one alone is
    usually the network), else None. look = a report's looks[name]."""
    ends = []
    for line in (look.get("log") or {}).get("updates") or []:
        msg = line.partition("[Update] ")[2]
        if msg.startswith("failed: "):
            ends.append(msg[len("failed: "):])
        elif "going back" in msg:
            ends.append("the new version didn't run steadily")
        elif msg.startswith(("up to date", "now running")) or re.match(r"installed \d", msg):
            ends.append(None)
    return ends[-1] if len(ends) >= 2 and ends[-1] and ends[-2] else None


def problems(reports):
    """{ticker id + kind: (ticker, sentence)} from each ticker's reports of the
    last day (crashing and updates: only its latest one)."""
    latest, recent, out = {}, {}, {}
    for r in reports:                      # oldest first
        latest[r["id"]] = r
        if hours_since(r["_posted"]) <= LOOK_BACK_H:
            recent.setdefault(r["id"], []).append(r)
    hosts = [r["host"] for r in latest.values()]
    for tid, r in latest.items():
        name = r["host"] if hosts.count(r["host"]) == 1 else f"{r['host']} ({r.get('model', tid)[13:]})"
        h = hours_since(r["_posted"])
        if h > SILENT_H:
            ago = f"{h / 24:.0f} days" if h >= 48 else f"{h:.0f} hours"
            out[tid + ":silent"] = (name, f"No report for {ago}. Is it plugged in and online?")
            continue                       # the rest of an old report says nothing about today
        day = recent.get(tid, [r])
        c = max(map(hottest, day))
        if c >= HOT_C:
            out[tid + ":hot"] = (name, f"Running hot: {c:.0f} C. A heatsink or more air around it would help.")
        for look, v in (r.get("looks") or {}).items():
            if v.get("broken"):
                out[f"{tid}:broken:{look}"] = (name, f"The {look} look keeps crashing; it switched to the other one.")
            err = update_trouble(v)
            if err:
                out[f"{tid}:update:{look}"] = (name, f"The {look} look can't update (still {v.get('version')}): {err}")
        for one in day:
            if any(k == "Effects" and "falling behind" in str(v) for k, v, _ok in health_rows(one)):
                out[tid + ":slow"] = (name, f"Too slow for all the effects, so some were switched off ({when(one)}).")
        if not isinstance(r.get("health"), list):
            out[tid + ":remote"] = (name, "Its web remote didn't answer, so the ticker may not be running.")
        for one in day:                    # a later failure of the same line replaces an earlier one
            for k, v, ok in health_rows(one):
                if not ok and k not in OWN_ALERT:
                    out[f"{tid}:health:{k}"] = (name, f"{k} ({when(one)}): {v}")
    return out


def notify(title, text):
    subprocess.run(["notify-send", "-a", "Sportsball", "-i", "applications-games", title, text], check=False)


def check():
    now = problems(fleet.reports())
    try:
        with open(STATE) as f:
            said = json.load(f)
    except (OSError, ValueError):
        said = {}
    for key, (name, text) in now.items():
        print(f"{name}: {text}")
        if time.time() - said.get(key, {}).get("at", 0) > AGAIN_S:
            notify(name, text)
            said[key] = {"at": time.time(), "name": name}
    for key in [k for k in said if k not in now]:
        if key.endswith(":silent"):
            notify(said[key]["name"], "Reporting again.")
        del said[key]
    if not now:
        print("all tickers fine")
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w") as f:
        json.dump(said, f)


def install():
    sh = os.path.join(os.path.dirname(os.path.abspath(__file__)), "watch.sh")
    os.makedirs(UNITS, exist_ok=True)
    with open(f"{UNITS}/{NAME}.service", "w") as f:
        f.write(f"[Unit]\nDescription=Check the Sportsball tickers' status reports\n\n[Service]\nType=oneshot\n"
                f"ExecStart=\"{sh}\"\nRestart=on-failure\nRestartSec=10min\n")
    with open(f"{UNITS}/{NAME}.timer", "w") as f:
        f.write("[Unit]\nDescription=Check the Sportsball tickers every morning\n\n[Timer]\nOnCalendar=*-*-* 09:00\n"
                "Persistent=true\n\n[Install]\nWantedBy=timers.target\n")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", f"{NAME}.timer"], check=True)


def remove():
    subprocess.run(["systemctl", "--user", "disable", "--now", f"{NAME}.timer"], check=False)
    for ext in ("service", "timer"):
        if os.path.exists(f"{UNITS}/{NAME}.{ext}"):
            os.remove(f"{UNITS}/{NAME}.{ext}")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)


if __name__ == "__main__":
    if "--print" in sys.argv:
        for who, what in problems(fleet.reports()).values():
            print(f"{who}: {what}")
    elif "--install" in sys.argv:
        install()
    elif "--remove" in sys.argv:
        remove()
    else:
        check()
