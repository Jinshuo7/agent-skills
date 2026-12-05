# jobs.json format

One file = one batch = one L4 session. Paths are absolute or relative to the jobs.json file.

```json
{
  "jobs": [
    {"id": "alley_wide", "kind": "gen", "prompt": "...", "ratio": "16:9", "n": 4},
    {"id": "alley_hero", "kind": "gen", "prompt": "...", "ratio": "2:3", "seed": 42},
    {"id": "alley_night", "kind": "edit", "after": "alley_hero", "prompt": "Make it night with neon rain."},
    {"id": "ref_snow", "kind": "edit", "image": "refs/street.png", "prompt": "Add falling snow."},
    {"id": "my_wf", "kind": "workflow", "workflow": "wf/my_flow_api.json",
     "set": {"6.inputs.text": "a red bicycle", "3.inputs.seed": 7}}
  ],
  "models": [
    {"repo": "some-org/some-model", "file": "model.safetensors", "dir": "checkpoints"}
  ]
}
```

| Field | Jobs | Meaning |
|---|---|---|
| `id` | all | Unique; becomes `<id>.png`. With `n`, ids become `<id>_1`, `<id>_2`, ... |
| `kind` | all | `gen` = MOSS-Image, `edit` = Qwen-Image-2.1, `workflow` = the user's own exported ComfyUI graph |
| `prompt` | gen, edit | gen: the full image prompt. edit: the change instruction, one change per job reads best |
| `ratio` | gen | `1:1` (default), `16:9`, `9:16`, `4:3`, `3:4`, `3:2`, `2:3`, `21:9`. Or give `width` + `height` (multiples of 16) |
| `n` | gen | Number of variations. With a `seed`, seeds are seed, seed+1, ...; otherwise random |
| `seed` | gen, edit | Omit for random; the used seed is always reported in run.json |
| `negative` | gen | Overrides the default negative prompt |
| `steps` | gen, edit | Default 25 |
| `image` | edit | Source image file to upload |
| `after` | edit | Edit the output of an earlier job in the same batch (use the expanded id, e.g. `alley_wide_2`) |
| `workflow` | workflow | A ComfyUI "Export (API)" JSON file |
| `set` | workflow | `"node.inputs.field": value` overrides (prompt text, seed, image name) |
| `models` | top level | Extra Hugging Face files for workflow jobs; `dir` = ComfyUI models subfolder |

Workflow jobs can only use nodes built into ComfyUI. Custom nodes are not installed.

## Output (`--out DIR`)
- `<id>.png` per job, `request.json` (the jobs file as sent), `run.json` (per job: prompt, seed, seconds, peak VRAM, error; plus GPU minutes and units before/after), `run.log`, `comfy_server.log`.
