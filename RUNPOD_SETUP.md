# RunPod Serverless Setup Guide

This guide explains how to set up RunPod Serverless for the Indus Image Generator.

## Why Serverless?

- **Pay only for GPU time**: Workers spin up only when generating, then scale down
- **No idle costs**: Unlike persistent pods, you don't pay when not generating
- **Auto-scaling**: Handles multiple concurrent requests automatically
- **Cold start ~30s**: First request may take longer as worker initializes

## Prerequisites

1. RunPod account with credits
2. Your ComfyUI models uploaded to RunPod Network Storage
3. Your workflow file (`image_qwen_Image_2512.json`)

## Step 1: Set Up Network Storage

Your models should already be in your RunPod storage (Indus):

```
/runpod-volume/ComfyUI/models/
├── unet/
│   └── qwen_image_2512_bf16.safetensors
├── clip/
│   └── qwen_2.5_vl_7b_fp8_scaled.safetensors
├── vae/
│   └── qwen_image_vae.safetensors
└── loras/
    └── indus-style.safetensors
```

## Step 2: Create Serverless Template

1. Go to [RunPod Console](https://www.runpod.io/console/serverless)
2. Click **"New Template"**
3. Configure:

   - **Template Name**: `ComfyUI-Indus`
   - **Container Image**: `runpod/pytorch:2.4.0-py3.11-cuda12.4.1-devel-ubuntu22.04`
   - **Docker Command**: 
     ```bash
     cd /workspace && python handler.py
     ```
   - **Container Disk**: 20 GB (for ComfyUI installation)
   - **Volume Disk**: Mount your network storage at `/runpod-volume`
   - **Volume Mount Path**: `/runpod-volume`

4. Add environment variables:
   ```
   COMFYUI_PATH=/runpod-volume/ComfyUI
   ```

## Step 3: Deploy the Handler

Upload `runpod_handler.py` to your network storage and ensure it's available at the start.

Alternatively, use a custom Docker image with the handler pre-installed.

### Quick Docker Setup

Create a `Dockerfile`:

```dockerfile
FROM runpod/pytorch:2.4.0-py3.11-cuda12.4.1-devel-ubuntu22.04

# Install dependencies
RUN pip install runpod requests

# Copy handler
COPY runpod_handler.py /workspace/handler.py

# Set entry point
CMD ["python", "/workspace/handler.py"]
```

Build and push to Docker Hub, then use your image in the template.

## Step 4: Create Serverless Endpoint

1. Go to **Serverless** → **Endpoints**
2. Click **"New Endpoint"**
3. Configure:
   - **Endpoint Name**: `indus-image-gen`
   - **Template**: Select your `ComfyUI-Indus` template
   - **GPU Type**: RTX 4090, A40, or similar (24GB+ VRAM recommended)
   - **Active Workers**: 0 (scales from zero)
   - **Max Workers**: 3 (adjust based on needs)
   - **Idle Timeout**: 5 seconds
   - **Execution Timeout**: 300 seconds
   - **Flash Boot**: Enabled (faster cold starts)

4. Click **"Deploy"**

## Step 5: Get Your Credentials

1. **API Key**: Go to Settings → API Keys → Create new key
2. **Endpoint ID**: Shown on the Endpoints page (looks like `abc123xyz`)

## Step 6: Configure the App

In the Indus Image Generator UI:
1. Click the sparkle icon to enter the generator
2. Enter your **API Key** and **Endpoint ID**
3. Click **Connect**

Or set environment variables:
```bash
export RUNPOD_API_KEY="your_api_key"
export RUNPOD_ENDPOINT_ID="your_endpoint_id"
python app.py
```

## Troubleshooting

### "Worker taking too long to start"
- First request after idle may take 30-60s for cold start
- Ensure your models are on fast network storage
- Check worker logs in RunPod console

### "Model not found"
- Verify model paths in your network storage
- Check the workflow JSON references correct filenames

### "Out of memory"
- Use a GPU with more VRAM (24GB+ recommended for Qwen models)
- Reduce image dimensions

## Cost Estimation

With RTX 4090 (~$0.44/hr):
- Cold start: ~30 seconds = ~$0.004
- Generation: ~20-40 seconds = ~$0.003-0.005
- **Per image**: ~$0.007-0.009

Compare to persistent pod at $0.44/hr = $10.56/day even when idle!

## Alternative: GPU Pod (Always-On)

If you prefer consistent performance without cold starts:

1. Create a GPU Pod with your template
2. Get the pod URL (e.g., `https://pod-id-8188.proxy.runpod.net`)
3. Use the direct ComfyUI API instead of serverless

Note: You'll pay for the full pod runtime even when idle.
