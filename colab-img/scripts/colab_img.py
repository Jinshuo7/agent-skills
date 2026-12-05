#!/usr/bin/env python3
"""Run image jobs on a Colab L4 through ComfyUI, then always stop the GPU.

  python3 -I colab_img.py status                     # live sessions + unit balance
  python3 -I colab_img.py run jobs.json --out DIR    # one L4 session for the whole batch
  python3 -I colab_img.py run jobs.json --out DIR --dry-run   # check + estimate only, no GPU
  python3 -I colab_img.py stop                        # stop this tool's session

jobs.json: see ../references/jobs-format.md. Standard library only.
"""
import argparse, json, os, shutil, subprocess, sys, tempfile, time, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SESSION = "colab-img"
RATIOS = {"1:1": (1024, 1024), "16:9": (1344, 768), "9:16": (768, 1344), "4:3": (1152, 864),
          "3:4": (864, 1152), "3:2": (1216, 832), "2:3": (832, 1216), "21:9": (1536, 640)}
SEC = {"gen": 30, "edit": 33, "workflow": 45}  # measured on L4 (workflow: guess)
SETUP_MIN, RATE = 2.5, 2.73                      # min of setup per session, units/hr on L4


def colab_bin():
    if os.environ.get("COLAB_BIN"): return os.path.expanduser(os.environ["COLAB_BIN"])
    cfg = os.path.expanduser("~/.config/colab-img/config.json")
    if os.path.exists(cfg): return os.path.expanduser(json.load(open(cfg))["colab_bin"])
    found = shutil.which("colab")
    if not found: sys.exit("colab CLI not found: set COLAB_BIN or ~/.config/colab-img/config.json {\"colab_bin\": ...}")
    return found


COLAB = None
LOGF = None


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    if LOGF: LOGF.write(line + "\n"); LOGF.flush()


def colab(*args, stdin=None, timeout=90):
    """Every colab call has a watchdog: a hung call must never keep the GPU running."""
    try:
        p = subprocess.run([COLAB, *args], input=stdin, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, f"TIMEOUT after {timeout}s: colab {' '.join(args[:3])}"


def balance():
    _, out = colab("usage", timeout=60)
    for l in out.splitlines():
        if "balance" in l.lower():
            try: return float(l.split(":")[1].split()[0])
            except Exception: pass
    return None


def live_sessions():
    _, out = colab("sessions", timeout=60)
    return [] if "No active sessions" in out else [l for l in out.splitlines() if l.startswith("[")]


def expand(spec, base):
    """Fill defaults, expand n, resolve ratio, check files. Returns (jobs, uploads)."""
    jobs, uploads = [], {}
    for j in spec["jobs"]:
        n = int(j.pop("n", 1))
        for i in range(n):
            x = dict(j)
            if n > 1:
                x["id"] = f"{j['id']}_{i+1}"
                if j.get("seed") is not None: x["seed"] = j["seed"] + i
            x.setdefault("seed", None)
            if x["kind"] == "gen":
                x["width"], x["height"] = RATIOS[x.pop("ratio", "1:1")] if "width" not in x else (x["width"], x["height"])
            for key in ("image", "workflow"):
                if x.get(key):
                    path = x[key] if os.path.isabs(x[key]) else os.path.join(base, x[key])
                    if not os.path.isfile(path): sys.exit(f"missing {key} for job {x['id']}: {path}")
                    name = f"{x['id']}__{os.path.basename(path)}" if key == "image" else os.path.basename(path)
                    uploads[name] = path; x[key] = name
            if x["kind"] == "edit" and not x.get("image") and not x.get("after"):
                sys.exit(f"edit job {x['id']} needs image or after")
            jobs.append(x)
    ids = [j["id"] for j in jobs]
    if len(ids) != len(set(ids)): sys.exit("job ids must be unique")
    return jobs, uploads


def estimate(jobs):
    minutes = SETUP_MIN + sum(SEC[j["kind"]] for j in jobs) / 60 + 0.5
    return minutes, minutes / 60 * RATE


def start_l4(tries=6, wait_s=180):
    for i in range(1, tries + 1):
        rc, out = colab("new", "-s", SESSION, "--gpu", "L4", timeout=420)
        if rc == 0 and "READY" in out: return True
        log(f"L4 start attempt {i} failed: {out.strip().splitlines()[-1] if out.strip() else rc}")
        colab("stop", "-s", SESSION, timeout=120)
        if "503" not in out and "TIMEOUT" not in out: return False  # not a capacity problem: stop retrying
        if i < tries: time.sleep(wait_s)
    return False


def pull(remote_zip, local_zip, dest, timeout):
    rc, out = colab("download", "-s", SESSION, remote_zip, local_zip, timeout=timeout)
    if rc == 0 and os.path.exists(local_zip):
        with zipfile.ZipFile(local_zip) as z: z.extractall(dest)
        return True
    return False


def run(args):
    global LOGF
    spec_path = os.path.abspath(args.jobs)
    spec = json.load(open(spec_path))
    jobs, uploads = expand(spec, os.path.dirname(spec_path))
    minutes, units = estimate(jobs)
    max_min = args.max_min or min(90, max(15, int(minutes * 1.6) + 5))
    print(f"{len(jobs)} jobs ({', '.join(sorted({j['kind'] for j in jobs}))}); estimate {minutes:.1f} min, "
          f"{units:.2f} units on L4; hard stop at {max_min} min")
    live = live_sessions()
    if live:
        sys.exit("A Colab session is already running on this account (maybe Hermes or another agent):\n"
                 + "\n".join(live) + "\nNothing started. Wait for it to finish, then run again.")
    if args.dry_run: return
    out = os.path.abspath(args.out); os.makedirs(out, exist_ok=True)
    LOGF = open(os.path.join(out, "run.log"), "a")
    work = tempfile.mkdtemp(prefix="colab-img-")
    vm_spec = {"jobs": jobs, "models": spec.get("models", [])}
    json.dump(vm_spec, open(os.path.join(work, "jobs.json"), "w"), indent=2)
    shutil.copy(spec_path, os.path.join(out, "request.json"))
    b0 = balance(); log(f"balance before {b0}")
    t0 = time.time(); started = False; state = "not started"
    try:
        if not start_l4():
            state = "L4 did not start (see run.log)"; return
        started = True; log(f"L4 ready after {time.time()-t0:.0f}s"); t0 = time.time()  # GPU billing starts here
        files = [("vm_runner.py", os.path.join(HERE, "vm_runner.py")), ("jobs.json", os.path.join(work, "jobs.json"))]
        files += [(f"up_{name}", path) for name, path in uploads.items()]
        for name, path in files:
            for attempt in range(3):
                rc, o = colab("upload", "-s", SESSION, path, f"/content/{name}", timeout=180)
                if rc == 0: break
                log(f"upload {name} attempt {attempt+1}: {o.strip()[-200:]}")
            if rc != 0: state = f"upload of {name} failed"; return
        launcher = ("import os, shutil, subprocess\n"
                    "if os.path.exists('/content/job/run.log'): print('launched'); raise SystemExit\n"
                    "os.makedirs('/content/job/in', exist_ok=True)\n"
                    "for f in ('vm_runner.py', 'jobs.json'): shutil.move('/content/' + f, '/content/job/' + f)\n"
                    "for f in os.listdir('/content'):\n"
                    "    if f.startswith('up_'): shutil.move('/content/' + f, '/content/job/in/' + f[3:])\n"
                    "subprocess.Popen(['python', '/content/job/vm_runner.py'], stdout=open('/content/job/run.log', 'w'),\n"
                    "                 stderr=subprocess.STDOUT, start_new_session=True, cwd='/content/job')\n"
                    "print('launched')\n")
        # colab exec sometimes hangs on connect; the launcher is idempotent, so retry it
        for attempt in range(1, 5):
            rc, o = colab("exec", "-s", SESSION, stdin=launcher, timeout=90)
            if "launched" in o: break
            log(f"launch attempt {attempt}: {o.strip()[-200:]}")
            if "not found" in o or "appears to be lost" in o: break
        if "launched" not in o: state = f"launch failed: {o[-300:]}"; return
        log("job launched on the VM")
        # Poll by downloading the VM's small status.json: colab exec hangs too often to poll with.
        st_path = os.path.join(work, "status.json"); last = None; last_done = -1; misses = 0
        while True:
            time.sleep(20)
            rc, o = colab("download", "-s", SESSION, "/content/job/status.json", st_path, timeout=60)
            if "not found" in o or "appears to be lost" in o:
                state = "session lost (another agent on the account?)"; break
            try: st = json.load(open(st_path)) if rc == 0 else None
            except Exception: st = None
            if st is None:
                misses += 1
                if misses % 3 == 0: log(f"no status yet ({misses} polls): {o.strip()[-150:]}")
            else:
                misses = 0
                line = f"{st['state']}: {st['done']}/{st['total']} images, {st['note']}"
                if line != last: last = line; log(line)
                if st["done"] > last_done and st["done"] > 0:
                    last_done = st["done"]
                    pull("/content/job/partial.zip", os.path.join(work, "partial.zip"), os.path.join(work, "res"), 180)
                if st["state"] == "done": state = "done"; break
            if time.time() - t0 > max_min * 60: state = f"hard stop at {max_min} min"; break
        if state == "done" or "hard stop" in state:
            pull("/content/job/final.zip" if state == "done" else "/content/job/partial.zip",
                 os.path.join(work, "final.zip"), os.path.join(work, "res"), 300)
    finally:
        if started:
            rc, o = colab("stop", "-s", SESSION, timeout=120); log(f"stop: {o.strip()[-120:]}")
            if rc != 0:
                log("!! STOP FAILED: run `colab stop -s colab-img` now, or the GPU keeps billing")
        gpu_min = (time.time() - t0) / 60
        time.sleep(5); b1 = balance()
        finish(out, work, jobs, state, b0, b1, gpu_min)


def finish(out, work, jobs, state, b0, b1, gpu_min):
    res = os.path.join(work, "res"); results = {}
    if os.path.exists(os.path.join(res, "results.json")): results = json.load(open(os.path.join(res, "results.json")))
    by_id = {r["id"]: r for r in results.get("jobs", [])}
    report = {"state": state, "gpu": results.get("gpu"), "gpu_minutes": round(gpu_min, 1),
              "units_before": b0, "units_after": b1, "phases": results.get("phases"), "errors": results.get("errors", []), "jobs": []}
    for j in jobs:
        r = by_id.get(j["id"], {}); rec = {**j, **{k: r.get(k) for k in ("seed", "seconds", "peak_vram_mib", "error") if r.get(k) is not None}}
        files = r.get("files") or []
        if files and os.path.exists(os.path.join(res, files[0])):
            dst = os.path.join(out, f"{j['id']}.png"); shutil.copy(os.path.join(res, files[0]), dst); rec["file"] = dst
        elif "error" not in rec: rec["error"] = "no image (run ended before this job)"
        report["jobs"].append(rec)
    if os.path.exists(os.path.join(res, "comfy_server.log")): shutil.copy(os.path.join(res, "comfy_server.log"), out)
    json.dump(report, open(os.path.join(out, "run.json"), "w"), indent=2)
    ok = sum(1 for r in report["jobs"] if r.get("file"))
    used = f"{b0 - b1:.2f}" if b0 is not None and b1 is not None else "?"
    log(f"RESULT {state}: {ok}/{len(jobs)} images in {out}; {gpu_min:.1f} GPU-min; units {b0} -> {b1} (used {used}; balance can lag a few min)")
    for r in report["jobs"]:
        if r.get("error"): log(f"  {r['id']}: {str(r['error'])[:300]}")


def main():
    global COLAB
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run"); r.add_argument("jobs"); r.add_argument("--out", required=True)
    r.add_argument("--max-min", type=int); r.add_argument("--dry-run", action="store_true")
    sub.add_parser("status"); sub.add_parser("stop")
    a = ap.parse_args(); COLAB = colab_bin()
    if a.cmd == "status":
        print("\n".join(live_sessions()) or "No live sessions."); print(f"Balance: {balance()} units")
    elif a.cmd == "stop":
        print(colab("stop", "-s", SESSION, timeout=120)[1])
    else:
        run(a)


if __name__ == "__main__":
    main()
