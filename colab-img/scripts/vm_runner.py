# Runs ON the Colab VM, in the background, started by colab_img.py.
# Usage: python vm_runner.py   (reads /content/job/jobs.json, writes /content/job/out/ + run.log + DONE)
# Installs ComfyUI, downloads only the models the jobs need, runs each job through the ComfyUI API.
import json, os, random, shutil, subprocess, sys, threading, time, urllib.request, urllib.error

J = "/content/job"; OUT = f"{J}/out"; C = "/content/ComfyUI"; URL = "http://127.0.0.1:8188"
os.makedirs(OUT, exist_ok=True)
SPEC = json.load(open(f"{J}/jobs.json"))
R = {"phases": {}, "jobs": [], "errors": []}
peak = {"mib": 0}

MOSS = {"Comfy-Org/MOSS-Image": ["diffusion_models/moss_image_sft_int8_convrot.safetensors",
                                 "text_encoders/qwen3.5_9b_w4a8_gptq.safetensors",
                                 "vae/flux2-vae_small.safetensors"]}
QWEN = {"Comfy-Org/Qwen-Image-2.1": ["diffusion_models/qwen_image_2.1_int8_convrot.safetensors",
                                     "text_encoders/qwen3vl_8b_int8_convrot.safetensors",
                                     "vae/qwen_image_2.1_vae_bf16.safetensors"]}
NEG = "nsfw, worst quality, bad anatomy, watermark, jpeg artifact"

def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)
def save(): json.dump(R, open(f"{OUT}/results.json", "w"), indent=2)

def status(state, note=""):
    # The local side polls this by download (no colab exec): keep it small, write it atomically.
    done = sum(1 for j in R["jobs"] if j.get("files"))
    tmp = f"{J}/status.tmp"
    json.dump({"state": state, "done": done, "total": len(SPEC["jobs"]), "note": note, "t": time.strftime("%H:%M:%S")}, open(tmp, "w"))
    os.replace(tmp, f"{J}/status.json")

def snapshot():
    shutil.make_archive(f"{J}/partial_tmp", "zip", OUT); os.replace(f"{J}/partial_tmp.zip", f"{J}/partial.zip")

def sh(cmd):
    log("$", cmd); subprocess.run(cmd, shell=True, check=True)

def vram_sampler():
    while True:
        try:
            v = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                               capture_output=True, text=True).stdout.split()[0]
            peak["mib"] = max(peak["mib"], int(v))
        except Exception: pass
        time.sleep(1)

def api(path, data=None):
    req = urllib.request.Request(URL + path, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json"})
    try: return json.load(urllib.request.urlopen(req, timeout=30))
    except urllib.error.HTTPError as e: return {"http_error": e.code, "body": e.read().decode()[:3000]}

def phase(name, fn):
    t = time.time(); status("running", name)
    try: fn(); R["phases"][name] = round(time.time() - t, 1)
    except Exception as e:
        R["phases"][name] = f"FAILED after {round(time.time()-t,1)}s"; R["errors"].append(f"{name}: {e}"); save(); raise
    save()

# ---------- setup ----------
def install():
    if not os.path.exists(C): sh(f"git clone --depth 1 https://github.com/Comfy-Org/ComfyUI {C}")
    sh(f"pip install -q -r {C}/requirements.txt")
    R["gpu"] = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                              capture_output=True, text=True).stdout.strip()
    R["comfy_commit"] = subprocess.run(["git", "-C", C, "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()

def download():
    from huggingface_hub import hf_hub_download
    from concurrent.futures import ThreadPoolExecutor
    kinds = {j["kind"] for j in SPEC["jobs"]}
    want = []
    if "gen" in kinds: want += [(r, f, None) for r, fs in MOSS.items() for f in fs]
    if "edit" in kinds: want += [(r, f, None) for r, fs in QWEN.items() for f in fs]
    for m in SPEC.get("models", []):  # extra models for "workflow" jobs: {"repo","file","dir"?}
        want.append((m["repo"], m["file"], m.get("dir")))
    def get(x):
        repo, f, d = x
        p = hf_hub_download(repo, f, local_dir=f"{C}/models/_hf")
        dest = f"{C}/models/{d}/{os.path.basename(f)}" if d else f"{C}/models/{f}"
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if not os.path.exists(dest): os.replace(p, dest)
        return dest
    with ThreadPoolExecutor(6) as ex:
        for p in ex.map(get, want): log("model", p)

def start_server():
    subprocess.Popen(["python", "main.py", "--listen", "127.0.0.1", "--port", "8188", "--disable-auto-launch"],
                     cwd=C, stdout=open(f"{OUT}/comfy_server.log", "w"), stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(300):
        try: urllib.request.urlopen(URL + "/system_stats", timeout=5); return
        except Exception: time.sleep(2)
    raise RuntimeError("ComfyUI did not start; see comfy_server.log")

# ---------- graphs (official template subgraphs, prompt enhancer off) ----------
def gen_graph(j, prefix):
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "moss_image_sft_int8_convrot.safetensors", "weight_dtype": "default"}},
        "15": {"class_type": "SkipLayerGuidanceDiTSimple", "inputs": {"model": ["1", 0], "double_layers": "", "single_layers": "22", "start_percent": 0.0, "end_percent": 0.5}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3.5_9b_w4a8_gptq.safetensors", "type": "moss_image", "device": "default"}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": j["prompt"], "clip": ["2", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": j.get("negative", NEG), "clip": ["2", 0]}},
        "6": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": j["width"], "height": j["height"], "batch_size": 1}},
        "7": {"class_type": "KSampler", "inputs": {"model": ["15", 0], "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["6", 0],
              "seed": j["seed"], "steps": j.get("steps", 25), "cfg": 2.5, "sampler_name": "er_sde", "scheduler": "simple", "denoise": 1.0}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "flux2-vae_small.safetensors"}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": prefix}},
    }

def edit_graph(j, prefix):
    return {
        "451": {"class_type": "UNETLoader", "inputs": {"unet_name": "qwen_image_2.1_int8_convrot.safetensors", "weight_dtype": "default"}},
        "480": {"class_type": "QwenImage21Cache", "inputs": {"model": ["451", 0], "device": "auto", "dtype": "default"}},
        "453": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl_8b_int8_convrot.safetensors", "type": "qwen_image", "device": "default"}},
        "454": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_2.1_vae_bf16.safetensors"}},
        "470": {"class_type": "LoadImage", "inputs": {"image": j["image"]}},
        "474": {"class_type": "TextEncodeQwenImage21", "inputs": {"clip": ["453", 0], "vae": ["454", 0], "prompt": j["prompt"], "negative_prompt": "",
                "resolution": 1024, "images.image_1": ["470", 0]}},
        "458": {"class_type": "KSampler", "inputs": {"model": ["480", 0], "positive": ["474", 0], "negative": ["474", 1], "latent_image": ["474", 2],
                "seed": j["seed"], "steps": j.get("steps", 25), "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0}},
        "457": {"class_type": "VAEDecode", "inputs": {"samples": ["458", 0], "vae": ["454", 0]}},
        "461": {"class_type": "SaveImage", "inputs": {"images": ["457", 0], "filename_prefix": prefix}},
    }

def workflow_graph(j, prefix):
    # A ComfyUI "Export (API)" JSON. j["set"] maps "node.inputs.field" -> value (prompt, seed, image...).
    g = json.load(open(f"{J}/in/{j['workflow']}"))
    for path, val in j.get("set", {}).items():
        node, _, field = path.split(".", 2)
        g[node]["inputs"][field] = val
    for n in g.values():
        if n.get("class_type") == "SaveImage": n["inputs"]["filename_prefix"] = prefix
    return g

def run_job(j):
    peak["mib"] = 0; t = time.time()
    graph = {"gen": gen_graph, "edit": edit_graph, "workflow": workflow_graph}[j["kind"]](j, j["id"])
    r = api("/prompt", {"prompt": graph, "client_id": "colab-img"})
    rec = {k: j.get(k) for k in ("id", "kind", "prompt", "seed", "width", "height", "image", "workflow")}
    if "prompt_id" not in r:
        rec["error"] = r; R["jobs"].append(rec); save(); log("REJECTED", j["id"], str(r)[:500]); return
    pid = r["prompt_id"]
    while True:
        h = api(f"/history/{pid}")
        if pid in h:
            st = h[pid].get("status", {})
            rec["seconds"] = round(time.time() - t, 1); rec["peak_vram_mib"] = peak["mib"]
            if st.get("status_str") == "success":
                rec["files"] = [i["filename"] for o in h[pid]["outputs"].values() for i in o.get("images", [])]
                for f in rec["files"]: shutil.copy(f"{C}/output/{f}", f"{OUT}/{f}")
            else:
                rec["error"] = [m for m in st.get("messages", []) if m[0] == "execution_error"][:1] or st
            break
        time.sleep(1)
    R["jobs"].append(rec); save(); snapshot(); status("running", f"finished {j['id']}")
    log(j["kind"], j["id"], rec.get("seconds"), "s", "peak", rec.get("peak_vram_mib"), "MiB", "ERROR" if "error" in rec else "ok")

def main():
    threading.Thread(target=vram_sampler, daemon=True).start()
    phase("install_s", install); phase("download_s", download); phase("server_start_s", start_server)
    os.makedirs(f"{C}/input", exist_ok=True)
    for f in os.listdir(f"{J}/in"): shutil.copy(f"{J}/in/{f}", f"{C}/input/{f}")
    for j in SPEC["jobs"]:
        if j.get("seed") is None: j["seed"] = random.randint(0, 2**31 - 1)
        if j["kind"] == "edit" and j.get("after"):  # edit an image made earlier in this same run
            src = next((x for x in R["jobs"] if x["id"] == j["after"] and x.get("files")), None)
            if not src: R["jobs"].append({"id": j["id"], "kind": "edit", "error": f"source job {j['after']} has no image"}); save(); continue
            j["image"] = src["files"][0]; shutil.copy(f"{OUT}/{j['image']}", f"{C}/input/{j['image']}")
        run_job(j)

try: main()
except Exception as e: R["errors"].append(f"fatal: {e}")
finally:
    save(); shutil.make_archive(f"{J}/final", "zip", OUT); open(f"{J}/DONE", "w").write("done")
    status("done", "; ".join(R["errors"])[:300]); log("DONE")
