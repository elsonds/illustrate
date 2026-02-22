# Deploy Indus ComfyUI to RunPod Serverless

## Prerequisites
- Docker installed locally (or use RunPod's GitHub-based build)
- Docker Hub account (free) for pushing the image
- RunPod account with credits

## Option A: Build Locally & Push to Docker Hub

```bash
cd serverless/

# Build (takes 20-30 min due to model downloads ~15GB)
docker build -t YOUR_DOCKERHUB_USER/indus-comfyui:latest .

# Push
docker login
docker push YOUR_DOCKERHUB_USER/indus-comfyui:latest
```

## Option B: Use GitHub + RunPod Auto-Build

1. Create a GitHub repo and push the `serverless/` folder contents
2. In RunPod, create a Serverless Template linked to the repo
3. RunPod builds the image for you (slower but no local Docker needed)

## Create the Serverless Endpoint

1. Go to https://www.runpod.io/console/serverless
2. Create **New Template**:
   - Name: `indus-comfyui`
   - Container Image: `YOUR_DOCKERHUB_USER/indus-comfyui:latest`
   - Container Disk: 30 GB
3. Create **New Endpoint**:
   - Template: `indus-comfyui`
   - GPU: RTX 4090 or A40 (24GB+ VRAM required)
   - Min Workers: 0
   - Max Workers: 3
   - Idle Timeout: 5s
   - Execution Timeout: 600s
   - Flash Boot: ON
4. Copy the **Endpoint ID** and update `app.py`

## Test

```bash
curl -X POST https://api.runpod.ai/v2/YOUR_ENDPOINT_ID/runsync \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"input": {"workflow": ...your API workflow JSON...}}'
```
