# Indus Design Studio — Setup & Code Structure

## Code Structure

```
dark-studio3.0/
├── app.py                        # Flask app, routes, RunPod serverless + S3 gallery
├── requirements.txt              # Python dependencies
├── .env.example                  # Template for env vars (copy to .env)
├── .gitignore                    # Excludes .env, .venv, __pycache__
├── SETUP.md                      # This file
├── image_qwen_Image_2512.json   # ComfyUI workflow (prompt-only)
├── image_controlnet_2512.json   # ComfyUI workflow (with reference image)
├── templates/
│   └── index.html                # Single-page UI
└── serverless/
    ├── Dockerfile                # Docker image for RunPod serverless
    ├── handler.py                # RunPod serverless handler (ComfyUI)
    ├── start.sh                  # Worker startup script
    └── DEPLOY.md                 # Serverless deployment guide
```

---

## Quick Start

```bash
# 1. Create venv & install deps
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. Configure
cp .env.example .env
# Edit .env with your RunPod keys

# 3. Run
python app.py
# Open http://127.0.0.1:5001
```

---

## Environment Variables

Copy `.env.example` to `.env` and fill in values.

| Variable | Required | Purpose |
|----------|----------|---------|
| `RUNPOD_API_KEY` | Yes | RunPod API key |
| `RUNPOD_ENDPOINT_ID` | Yes | Serverless endpoint ID |
| `RUNPOD_S3_ACCESS_KEY` | For gallery | RunPod S3 API access key |
| `RUNPOD_S3_SECRET_KEY` | For gallery | RunPod S3 API secret key |
| `RUNPOD_NETWORK_VOLUME_ID` | For gallery | Network volume ID (= S3 bucket) |
| `RUNPOD_S3_ENDPOINT` | For gallery | S3 endpoint URL for your datacenter |
| `RUNPOD_S3_REGION` | For gallery | Datacenter region (e.g. US-NC-2) |
| `PHONEPE_API_URL` | No | PhonePe API URL (Camera/Edit modes) |
| `PHONEPE_API_TOKEN` | No | PhonePe JWT token |
| `GOOGLE_CLIENT_ID` | No | Google OAuth client ID |
| `GOOGLE_CLIENT_SECRET` | No | Google OAuth secret |
| `FLASK_SECRET_KEY` | Prod | Random string for sessions |

---

## Key Routes

| Route | Method | Purpose |
|-------|--------|---------|
| `/` | GET | Main UI |
| `/comfyui/status` | GET | RunPod connection status |
| `/comfyui/health` | GET | Detailed worker/queue health |
| `/comfyui/generate` | POST | Generate an image (serverless or pod) |
| `/comfyui/gallery` | GET | List all S3 gallery images |
| `/comfyui/gallery/image/<key>` | GET | Serve an image from S3 |
| `/generate` | POST | PhonePe API proxy (Camera/Edit) |

---

## How Images Are Stored

1. **Serverless handler** generates an image via ComfyUI on an ephemeral worker
2. The handler saves a copy to the **network volume** at `/runpod-volume/ComfyUI/output/`
3. The Flask backend also saves a copy to **S3** (under `gallery/` prefix) with metadata
4. The gallery scans the **entire S3 volume** for any image file (.png, .jpg, .webp)

---

## Before Git Push

1. **Never commit `.env`** — it's in `.gitignore`
2. **Use `.env.example`** — documents env vars without real secrets
3. **No secrets in code** — all config comes from env vars
4. **Hosting:** Set env vars in your platform (Render, Railway, etc.)
