---
name: colab-img
description: Generate images with MOSS-Image and edit images with Qwen-Image-2.1 on the user's Google Colab L4, paid from their Google AI Pro units. Use when the user asks to generate, vary or edit images "on Colab" or with MOSS or Qwen 2.1, or to run their own exported ComfyUI workflow on Colab.
---

# colab-img

Turns a natural-language image request into one **batch** that runs on a Colab L4 through headless ComfyUI. The GPU always stops when the batch ends. `<skill>` is this skill's folder. The script is `<skill>/scripts/colab_img.py`; run it with `python3 -I`.

## Fixed routing
- **Generate** = MOSS-Image (`kind: gen`). **Edit** = Qwen-Image-2.1 (`kind: edit`). The user's own exported graph = `kind: workflow`.
- The model files and sampler settings live in `scripts/vm_runner.py`. Change them there only when the user asks.
- GPU: L4 only. T4 is 4x slower and the larger GPUs burn the unit budget.

## Budget (200 units a month from Google AI Pro, never buy more)
- L4 bills 2.73 units/hr by the minute while the session is on. Each session costs ~2.5 min of setup.
- Approximate time per image: gen 30 s (~0.023 units), edit 33 s. Put everything for one request into one batch.
- Never run `colab pay`.
- Qwen-Image-2.1 is under a non-commercial licence: fine for personal and previs work. If the user says the images are for client work, flag it before running.

## Steps
1. **Read the request.** Turn it into jobs: subject, style, ratio, how many variations, which edits. Write each prompt in full. MOSS follows long descriptive prompts with the style named first. Edits read best as one change per job.
2. **Write `jobs.json`** in `colab-img/<YYYY-MM-DD>/<slug>/` inside the current project. Format: `<skill>/references/jobs-format.md`.
3. **Dry run:** `python3 -I <skill>/scripts/colab_img.py run jobs.json --out . --dry-run`. It prints the estimate and refuses if any Colab session is already live: another agent (Hermes) shares the account, so wait and tell the user rather than stop a session this skill didn't start.
4. **Confirm** in one line: job count, minutes, units. Over 20 images or 1 unit, wait for a yes; under that, a one-line heads-up is enough.
5. **Run** the same command without `--dry-run`, in the background. It starts the L4 (retrying "no capacity" 503s, which cost nothing, for up to 18 min), pulls finished images every 2 min, and has a hard stop. Tell the user it's running and come back when it exits.
6. **Check the result.** The last `RESULT` line and `run.json` give images made, errors, GPU minutes and units used. If the log shows `STOP FAILED`, run `python3 -I <skill>/scripts/colab_img.py stop` and confirm with `status` that no session is live.
7. **Show** the images (a visual check goes to a visual-checker subagent when the project uses one). Report the seed of each image so a good one can be redone or varied. Prompts, seeds and outputs stay in the run folder.

## When something fails
Report the exact error from `run.log`, `run.json` or `comfy_server.log`, and stop. Common causes: L4 never free (try a quieter hour), session lost (another agent used the account), a ComfyUI node error after a ComfyUI update (the graphs follow the official templates).

## Setup (once per machine)
- `pip install google-colab-cli` in a venv. The user runs `colab login` themselves; never handle their Google sign-in or token.
- Point the script at the CLI: `~/.config/colab-img/config.json` with `{"colab_bin": "<venv>/bin/colab"}`, or the `COLAB_BIN` env var.
- `python3 -I <skill>/scripts/colab_img.py status` shows live sessions and the balance.
