import os
import json
import time
import random
import uuid
import base64
import threading
import traceback

os.environ['PYTHONUNBUFFERED'] = '1'

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

try:
    import certifi
    os.environ['SSL_CERT_FILE'] = certifi.where()
    os.environ['REQUESTS_CA_BUNDLE'] = certifi.where()
except ImportError:
    pass

from flask import Flask, render_template, request, jsonify, Response
from flask_login import LoginManager, UserMixin
import requests

app = Flask(__name__)
app.secret_key = os.environ.get('FLASK_SECRET_KEY', 'dev-secret-change-in-production')

# =============================================================================
# CONFIGURATION (from environment - see .env.example)
# =============================================================================

# PhonePe API (optional - for Camera/Edit modes)
EXTERNAL_API_URL = os.environ.get('PHONEPE_API_URL', '')
API_TOKEN = os.environ.get('PHONEPE_API_TOKEN', '')
API_MODEL = os.environ.get('PHONEPE_API_MODEL', '')
PHONEPE_ENABLED = bool(EXTERNAL_API_URL and API_TOKEN)

# RunPod (required for Indus Style Generator)
RUNPOD_API_KEY = os.environ.get('RUNPOD_API_KEY', '')
RUNPOD_ENDPOINT_ID = os.environ.get('RUNPOD_ENDPOINT_ID', '')

# RunPod S3 (optional - for persistent gallery from network volume)
RUNPOD_S3_ACCESS_KEY = os.environ.get('RUNPOD_S3_ACCESS_KEY', '')
RUNPOD_S3_SECRET_KEY = os.environ.get('RUNPOD_S3_SECRET_KEY', '')
RUNPOD_NETWORK_VOLUME_ID = os.environ.get('RUNPOD_NETWORK_VOLUME_ID', '')
RUNPOD_S3_ENDPOINT = os.environ.get('RUNPOD_S3_ENDPOINT', '')
RUNPOD_S3_REGION = os.environ.get('RUNPOD_S3_REGION', '')
RUNPOD_S3_GALLERY_PREFIX = os.environ.get('RUNPOD_S3_GALLERY_PREFIX', 'gallery/').rstrip('/') + '/'
S3_CREDENTIALS_OK = bool(RUNPOD_S3_ACCESS_KEY and RUNPOD_S3_SECRET_KEY)

_s3_working_endpoint = None


def _get_s3_config():
    """Return (bucket, endpoint, region) for S3."""
    vol_id = (RUNPOD_NETWORK_VOLUME_ID or '').strip()
    if not vol_id:
        return None, None, None
    endpoint = (RUNPOD_S3_ENDPOINT or '').strip()
    region = (RUNPOD_S3_REGION or 'US-NC-2').strip()
    return vol_id, endpoint, region


S3_DATACENTERS = [
    ('EUR-IS-1', 'https://s3api-eur-is-1.runpod.io/'),
    ('US-NC-2', 'https://s3api-us-nc-2.runpod.io/'),
    ('US-CA-2', 'https://s3api-us-ca-2.runpod.io/'),
    ('EU-CZ-1', 'https://s3api-eu-cz-1.runpod.io/'),
    ('US-GA-2', 'https://s3api-us-ga-2.runpod.io/'),
]


def _make_s3_client(endpoint, region):
    """Create boto3 S3 client with given endpoint."""
    try:
        import boto3
        from botocore.config import Config
        return boto3.client(
            's3',
            aws_access_key_id=RUNPOD_S3_ACCESS_KEY,
            aws_secret_access_key=RUNPOD_S3_SECRET_KEY,
            region_name=region,
            endpoint_url=endpoint.rstrip('/') + '/',
            config=Config(read_timeout=60, retries={'max_attempts': 2, 'mode': 'standard'}),
        )
    except Exception:
        return None


def get_s3_client():
    """Create boto3 S3 client for RunPod network volume."""
    if not S3_CREDENTIALS_OK:
        return None
    bucket, endpoint, region = _get_s3_config()
    if not bucket or not endpoint:
        return None
    return _make_s3_client(endpoint, region or RUNPOD_S3_REGION)


def save_generation_to_s3(image_b64, prompt='', width=None, height=None, elapsed_time=None, filename=None):
    """Save generated image and metadata to RunPod S3."""
    if not S3_CREDENTIALS_OK:
        return None
    client = get_s3_client()
    if not client:
        return None
    bucket, _, _ = _get_s3_config()
    if not bucket:
        return None
    try:
        key_base = f"{RUNPOD_S3_GALLERY_PREFIX}{int(time.time())}_{uuid.uuid4().hex[:12]}"
        img_key = f"{key_base}.png"
        meta_key = f"{key_base}.json"
        data = base64.b64decode(image_b64)
        client.put_object(
            Bucket=bucket,
            Key=img_key,
            Body=data,
            ContentType='image/png',
        )
        meta = {
            'prompt': prompt or '',
            'width': width,
            'height': height,
            'time': elapsed_time,
            'filename': filename or '',
        }
        client.put_object(
            Bucket=bucket,
            Key=meta_key,
            Body=json.dumps(meta).encode('utf-8'),
            ContentType='application/json',
        )
        print(f"[Gallery] Saved to S3: {img_key}", flush=True)
        return img_key
    except Exception as e:
        print(f"[Gallery] Save to S3 failed: {e}", flush=True)
        return None


IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.webp')


def _list_all_images(client, bucket, limit):
    """Scan the entire S3 bucket for image files."""
    seen = set()
    items = []
    try:
        paginator = client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=bucket):
            for obj in (page.get('Contents') or []):
                k = obj.get('Key', '')
                k_lower = k.lower()
                if not any(k_lower.endswith(ext) for ext in IMAGE_EXTENSIONS):
                    continue
                if k in seen:
                    continue
                seen.add(k)
                meta = {'prompt': '', 'width': None, 'height': None, 'time': None}
                meta_key = k.rsplit('.', 1)[0] + '.json'
                try:
                    resp = client.get_object(Bucket=bucket, Key=meta_key)
                    meta = json.loads(resp['Body'].read().decode('utf-8'))
                except Exception:
                    pass
                items.append({
                    'key': k,
                    'prompt': meta.get('prompt', ''),
                    'width': meta.get('width'),
                    'height': meta.get('height'),
                    'time': meta.get('time'),
                    'size': obj.get('Size', 0),
                    'modified': obj.get('LastModified', '').isoformat() if hasattr(obj.get('LastModified', ''), 'isoformat') else '',
                })
                if len(items) >= limit:
                    return items
    except Exception:
        raise
    return items


def list_gallery_from_s3(limit=500):
    """List all images from the entire RunPod S3 volume."""
    if not S3_CREDENTIALS_OK:
        return []
    bucket, endpoint, region = _get_s3_config()
    if not bucket:
        return []
    endpoints_to_try = [(endpoint, region or RUNPOD_S3_REGION)]
    for dc_name, dc_url in S3_DATACENTERS:
        if (dc_url, dc_name) not in [(e, r) for e, r in endpoints_to_try]:
            endpoints_to_try.append((dc_url, dc_name))
    last_err = None
    for ep, reg in endpoints_to_try:
        client = _make_s3_client(ep, reg)
        if not client:
            continue
        try:
            items = _list_all_images(client, bucket, limit)
            items.sort(key=lambda x: x.get('modified', x['key']), reverse=True)
            global _s3_working_endpoint
            _s3_working_endpoint = (ep, reg)
            return items[:limit]
        except Exception as e:
            err_str = str(e).lower()
            if 'bucket does not exist' in err_str or 'invalidargument' in err_str or 'access denied' in err_str:
                last_err = e
                continue
            print(f"[Gallery] List S3 failed: {e}", flush=True)
            return []
    if last_err:
        print(f"[Gallery] List S3 failed (tried {len(endpoints_to_try)} datacenters): {last_err}", flush=True)
    return []


def get_gallery_image_from_s3(key):
    """Fetch image bytes from RunPod S3 by key."""
    if not S3_CREDENTIALS_OK:
        return None
    bucket, endpoint, region = _get_s3_config()
    if not bucket:
        return None
    ep, reg = _s3_working_endpoint or (endpoint, region or RUNPOD_S3_REGION)
    client = _make_s3_client(ep, reg)
    if not client:
        return None
    try:
        resp = client.get_object(Bucket=bucket, Key=key)
        return resp['Body'].read()
    except Exception as e:
        print(f"[Gallery] Get S3 object failed: {e}", flush=True)
        return None


# Google OAuth (optional - if not set, auth is disabled)
GOOGLE_CLIENT_ID = os.environ.get('GOOGLE_CLIENT_ID', '')
GOOGLE_CLIENT_SECRET = os.environ.get('GOOGLE_CLIENT_SECRET', '')
GOOGLE_DISCOVERY_URL = "https://accounts.google.com/.well-known/openid-configuration"
AUTH_ENABLED = bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)

# Pod configuration
POD_CONFIG = {
    'name': 'Indus-ComfyUI',
    'image': 'runpod/pytorch:2.4.0-py3.11-cuda12.4.1-devel-ubuntu22.04',
    'docker_args': 'bash -c "cd /workspace && ./run_gpu.sh"',
    'gpu_type': 'NVIDIA RTX PRO 6000 Blackwell Server Edition',
    'gpu_fallbacks': [
        'NVIDIA RTX PRO 6000 Blackwell Server Edition',
        'NVIDIA RTX PRO 6000 Blackwell Workstation Edition',
        'NVIDIA RTX PRO 6000 Blackwell Max-Q Workstation Edition',
        'NVIDIA GeForce RTX 4090',
        'NVIDIA L40S',
        'NVIDIA RTX A6000',
    ],
    'volume_name': 'Indus',
    'comfyui_port': 8188,
    'auto_stop_minutes': 5,
}

# =============================================================================
# GOOGLE AUTH
# =============================================================================

login_manager = LoginManager(app)
login_manager.login_view = 'login_page'


class User(UserMixin):
    def __init__(self, id_, email, name, picture):
        self.id = id_
        self.email = email
        self.name = name
        self.picture = picture


_users_cache = {}


@login_manager.user_loader
def load_user(user_id):
    return _users_cache.get(user_id)


def get_google_provider_cfg():
    try:
        r = requests.get(GOOGLE_DISCOVERY_URL, timeout=5)
        return r.json()
    except Exception:
        return None


# =============================================================================
# INDUS GPU POD MANAGER
# =============================================================================

class IndusGPU:
    """
    Manages a RunPod GPU Pod for ComfyUI image generation.
    
    Flow:
    1. Finds existing pod or creates one with the Indus template
    2. Starts the pod when a generation is requested
    3. Sends workflow directly to ComfyUI API on the pod
    4. Returns generated image
    5. Auto-stops pod after idle period to save costs
    """
    
    GRAPHQL_URL = "https://api.runpod.io/graphql"
    
    def __init__(self, api_key, config):
        self.api_key = api_key
        self.config = config
        self.pod_id = None
        self.pod_status = None
        self._stop_timer = None
        self._lock = threading.Lock()
    
    # --- GraphQL Helper ---
    
    def _gql(self, query, variables=None):
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        payload = {"query": query}
        if variables:
            payload["variables"] = variables
        
        try:
            resp = requests.post(self.GRAPHQL_URL, json=payload, headers=headers, timeout=30)
            data = resp.json()
            if 'errors' in data:
                print(f"[Indus] GraphQL error: {data['errors']}", flush=True)
            return data
        except Exception as e:
            print(f"[Indus] GraphQL failed: {e}", flush=True)
            return {"errors": [{"message": str(e)}]}
    
    # --- Pod Discovery ---
    
    def find_pod(self):
        """Find an existing Indus/ComfyUI pod"""
        result = self._gql('''
            query {
                myself {
                    pods {
                        id
                        name
                        desiredStatus
                        runtime { uptimeInSeconds }
                    }
                }
            }
        ''')
        
        pods = result.get('data', {}).get('myself', {}).get('pods', [])
        
        for pod in pods:
            name = pod.get('name', '').lower()
            if 'indus' in name or 'comfyui' in name:
                self.pod_id = pod['id']
                self.pod_status = pod.get('desiredStatus')
                print(f"[Indus] Found pod: {pod['name']} ({self.pod_id}) - {self.pod_status}", flush=True)
                return pod
        
        print(f"[Indus] No existing pod found", flush=True)
        return None
    
    def get_network_volume_id(self):
        """Get the Indus network volume ID"""
        result = self._gql('''
            query {
                myself {
                    networkVolumes { id name size dataCenterId }
                }
            }
        ''')
        
        volumes = result.get('data', {}).get('myself', {}).get('networkVolumes', [])
        for vol in volumes:
            if self.config['volume_name'].lower() in vol.get('name', '').lower():
                print(f"[Indus] Found volume: {vol['name']} ({vol['id']}) in {vol.get('dataCenterId')}", flush=True)
                return vol['id'], vol.get('dataCenterId')
        
        return None, None
    
    # --- Pod Lifecycle ---
    
    def get_pod_info(self):
        """Get current pod status"""
        if not self.pod_id:
            return None
        
        result = self._gql('''
            query Pod($podId: String!) {
                pod(input: {podId: $podId}) {
                    id name desiredStatus
                    runtime {
                        uptimeInSeconds
                        ports { ip isIpPublic privatePort publicPort type }
                    }
                }
            }
        ''', {"podId": self.pod_id})
        
        pod = result.get('data', {}).get('pod')
        if pod:
            self.pod_status = pod.get('desiredStatus')
        return pod
    
    def create_pod(self):
        """Create a new pod with the Indus configuration. Tries multiple GPU types."""
        volume_id, datacenter_id = self.get_network_volume_id()
        if not volume_id:
            return {"error": "Could not find 'Indus' network volume. Create it first in RunPod console."}
        
        # Try GPU types in order of preference
        gpu_types = self.config.get('gpu_fallbacks', [self.config['gpu_type']])
        
        for gpu_type in gpu_types:
            print(f"[Indus] Trying {gpu_type} in {datacenter_id}...", flush=True)
            
            result = self._gql('''
                mutation CreatePod($input: PodFindAndDeployOnDemandInput!) {
                    podFindAndDeployOnDemand(input: $input) {
                        id name desiredStatus imageName costPerHr machine { gpuDisplayName }
                    }
                }
            ''', {
                "input": {
                    "name": self.config['name'],
                    "imageName": self.config['image'],
                    "dockerArgs": self.config['docker_args'],
                    "gpuTypeId": gpu_type,
                    "networkVolumeId": volume_id,
                    "dataCenterId": datacenter_id,
                    "gpuCount": 1,
                    "volumeInGb": 0,
                    "volumeMountPath": "/workspace",
                    "containerDiskInGb": 50,
                    "ports": f"{self.config['comfyui_port']}/http,22/tcp",
                }
            })
            
            pod = result.get('data', {}).get('podFindAndDeployOnDemand')
            if pod:
                self.pod_id = pod['id']
                self.pod_status = 'RUNNING'
                gpu_name = pod.get('machine', {}).get('gpuDisplayName', gpu_type) if pod.get('machine') else gpu_type
                cost = pod.get('costPerHr', '?')
                print(f"[Indus] Pod created: {self.pod_id} on {gpu_name} (${cost}/hr)", flush=True)
                return pod
            
            error = result.get('errors', [{}])[0].get('message', '') if 'errors' in result else ''
            if 'SUPPLY_CONSTRAINT' in str(result) or 'no longer any instances' in error.lower():
                print(f"[Indus] {gpu_type} not available, trying next...", flush=True)
                continue
            else:
                print(f"[Indus] Failed: {error}", flush=True)
                return {"error": f"Failed to create pod: {error}"}
        
        return {"error": "No GPUs available in your data center. Please try again later or check RunPod console."}
    
    def start_pod(self):
        """Resume a stopped pod"""
        if not self.pod_id:
            return self.create_pod()
        
        print(f"[Indus] Starting pod {self.pod_id}...", flush=True)
        
        result = self._gql('''
            mutation PodResume($podId: String!, $gpuCount: Int!) {
                podResume(input: {podId: $podId, gpuCount: $gpuCount}) {
                    id desiredStatus costPerHr
                }
            }
        ''', {"podId": self.pod_id, "gpuCount": 1})
        
        pod = result.get('data', {}).get('podResume')
        if pod:
            self.pod_status = 'RUNNING'
            print(f"[Indus] Pod resuming (${pod.get('costPerHr', '?')}/hr)", flush=True)
            return pod
        
        # Resume failed - pod might be terminated, create new
        error = result.get('errors', [{}])[0].get('message', '') if 'errors' in result else ''
        print(f"[Indus] Resume failed ({error}), creating new pod...", flush=True)
        self.pod_id = None
        return self.create_pod()
    
    def stop_pod(self):
        """Stop the pod to save costs"""
        if not self.pod_id:
            return
        
        print(f"[Indus] Stopping pod {self.pod_id} to save costs...", flush=True)
        self._gql('''
            mutation PodStop($podId: String!) {
                podStop(input: {podId: $podId}) { id desiredStatus }
            }
        ''', {"podId": self.pod_id})
        self.pod_status = 'STOPPED'
        print(f"[Indus] Pod stopped", flush=True)
    
    # --- ComfyUI URL ---
    
    def get_comfyui_url(self):
        if not self.pod_id:
            return None
        return f"https://{self.pod_id}-{self.config['comfyui_port']}.proxy.runpod.net"
    
    # --- Wait for Ready ---
    
    def wait_for_comfyui(self, timeout=300):
        """Wait for pod boot + ComfyUI to be accessible"""
        start = time.time()
        url = self.get_comfyui_url()
        print(f"[Indus] Waiting for ComfyUI at {url}...", flush=True)
        
        last_log = 0
        while time.time() - start < timeout:
            elapsed = int(time.time() - start)
            
            # Log progress every 15s
            if elapsed - last_log >= 15:
                pod = self.get_pod_info()
                status = pod.get('desiredStatus', '?') if pod else '?'
                has_runtime = bool(pod and pod.get('runtime'))
                print(f"[Indus] {elapsed}s - Pod: {status}, Runtime: {has_runtime}", flush=True)
                last_log = elapsed
            
            # Try ComfyUI
            try:
                resp = requests.get(f"{url}/system_stats", timeout=10)
                if resp.status_code == 200:
                    print(f"[Indus] ComfyUI ready after {elapsed}s!", flush=True)
                    return True
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
                pass
            except Exception as e:
                pass
            
            time.sleep(5)
        
        print(f"[Indus] Timeout after {timeout}s waiting for ComfyUI", flush=True)
        return False
    
    # --- Ensure Running ---
    
    def ensure_running(self):
        """Ensure pod is running and ComfyUI is accessible. Returns True/False."""
        with self._lock:
            # Cancel any pending auto-stop
            self._cancel_stop_timer()
            
            # Find pod if we don't have one
            if not self.pod_id:
                self.find_pod()
            
            if self.pod_id:
                print(f"[Indus] Using existing pod: {self.pod_id}", flush=True)
                
                # Quick check: is ComfyUI already responding?
                try:
                    resp = requests.get(f"{self.get_comfyui_url()}/system_stats", timeout=10)
                    if resp.status_code == 200:
                        print(f"[Indus] ComfyUI already ready!", flush=True)
                        return True
                except:
                    pass
                
                # ComfyUI not responding - check pod state
                pod = self.get_pod_info()
                status = pod.get('desiredStatus', 'UNKNOWN') if pod else 'UNKNOWN'
                print(f"[Indus] Pod status: {status}", flush=True)
                
                if status == 'RUNNING':
                    # Pod running but ComfyUI not ready yet - just wait
                    return self.wait_for_comfyui()
                
                elif status in ['STOPPED', 'EXITED']:
                    # Need to start the pod
                    self.start_pod()
                    return self.wait_for_comfyui()
                
                elif status == 'UNKNOWN' and not pod:
                    # Pod terminated/gone - clear and create new
                    print(f"[Indus] Pod no longer exists, will create new", flush=True)
                    self.pod_id = None
                else:
                    # Some other state (STARTING, etc) - wait for it
                    return self.wait_for_comfyui()
            
            # No pod exists - create one
            print(f"[Indus] No pod found, creating new...", flush=True)
            result = self.create_pod()
            if isinstance(result, dict) and 'error' in result:
                return False
            return self.wait_for_comfyui()
    
    # --- Auto-Stop Timer ---
    
    def _cancel_stop_timer(self):
        if self._stop_timer:
            self._stop_timer.cancel()
            self._stop_timer = None
    
    def schedule_auto_stop(self):
        """Schedule pod stop after idle period"""
        self._cancel_stop_timer()
        delay = self.config['auto_stop_minutes'] * 60
        self._stop_timer = threading.Timer(delay, self._do_auto_stop)
        self._stop_timer.daemon = True
        self._stop_timer.start()
        print(f"[Indus] Auto-stop in {self.config['auto_stop_minutes']} min", flush=True)
    
    def _do_auto_stop(self):
        print(f"[Indus] Idle timeout - stopping pod...", flush=True)
        self.stop_pod()
    
    # --- ComfyUI API ---
    
    def upload_image(self, image_bytes, filename="input.png"):
        """Upload an image to ComfyUI's input folder and return the server filename"""
        url = f"{self.get_comfyui_url()}/upload/image"
        files = {"image": (filename, image_bytes, "image/png")}
        data = {"overwrite": "true"}
        resp = requests.post(url, files=files, data=data, timeout=30)
        result = resp.json()
        print(f"[Indus] Uploaded image: {result}", flush=True)
        return result.get("name", filename)

    def queue_prompt(self, workflow):
        url = f"{self.get_comfyui_url()}/prompt"
        resp = requests.post(url, json={"prompt": workflow}, timeout=30)
        return resp.json()
    
    def get_history(self, prompt_id):
        url = f"{self.get_comfyui_url()}/history/{prompt_id}"
        resp = requests.get(url, timeout=10)
        return resp.json()
    
    def get_image(self, filename, subfolder="", folder_type="output"):
        url = f"{self.get_comfyui_url()}/view"
        params = {"filename": filename, "subfolder": subfolder, "type": folder_type}
        resp = requests.get(url, params=params, timeout=60)
        return resp.content
    
    # --- Full Generation Pipeline ---
    
    def generate_image(self, workflow, timeout=300):
        """Queue workflow, wait for completion, return base64 image"""
        # Queue
        print("[Indus] Queuing workflow...", flush=True)
        queue_resp = self.queue_prompt(workflow)
        
        if 'error' in queue_resp:
            return {"error": f"ComfyUI queue error: {queue_resp['error']}"}
        
        prompt_id = queue_resp.get('prompt_id')
        if not prompt_id:
            return {"error": "No prompt_id from ComfyUI"}
        
        print(f"[Indus] Prompt ID: {prompt_id}", flush=True)
        
        # Poll for completion
        start = time.time()
        while time.time() - start < timeout:
            try:
                history = self.get_history(prompt_id)
                
                if prompt_id in history:
                    entry = history[prompt_id]
                    
                    # Check for outputs — prefer SaveImage (type=output) over PreviewImage (type=temp)
                    if 'outputs' in entry:
                        saved_img = None
                        any_img = None
                        for node_id, node_output in entry['outputs'].items():
                            if 'images' in node_output and node_output['images']:
                                img_info = node_output['images'][0]
                                if any_img is None:
                                    any_img = img_info
                                if img_info.get('type', 'output') == 'output':
                                    saved_img = img_info
                                    break
                        
                        best = saved_img or any_img
                        if best:
                            img_data = self.get_image(
                                filename=best['filename'],
                                subfolder=best.get('subfolder', ''),
                                folder_type=best.get('type', 'output')
                            )
                            
                            elapsed = round(time.time() - start, 2)
                            print(f"[Indus] Generated! {len(img_data)} bytes in {elapsed}s (node output type: {best.get('type', 'output')})", flush=True)
                            
                            return {
                                "image": base64.b64encode(img_data).decode('utf-8'),
                                "filename": best['filename'],
                                "prompt_id": prompt_id,
                                "time": elapsed
                            }
                    
                    # Check for errors
                    if 'status' in entry:
                        status = entry['status']
                        if status.get('status_str') == 'error':
                            error_msg = ""
                            for msg in status.get('messages', []):
                                if isinstance(msg, list) and len(msg) > 1 and msg[0] == 'execution_error':
                                    error_msg = msg[1].get('exception_message', str(msg[1]))
                            return {"error": f"ComfyUI error: {error_msg or status}"}
            except Exception as e:
                pass
            
            time.sleep(2)
        
        return {"error": f"Generation timeout after {timeout}s"}
    
    # --- Status ---
    
    def get_status(self):
        """Get current system status for the frontend"""
        if not self.pod_id:
            self.find_pod()
        
        if not self.pod_id:
            return {
                'connected': True,
                'pod_status': 'none',
                'message': 'Ready to create GPU pod on first generation'
            }
        
        pod = self.get_pod_info()
        if not pod:
            return {'connected': True, 'pod_status': 'unknown', 'message': 'Pod status unknown'}
        
        status = pod.get('desiredStatus', 'UNKNOWN')
        
        if status == 'RUNNING' and pod.get('runtime'):
            uptime = pod['runtime'].get('uptimeInSeconds', 0)
            # Check if ComfyUI is actually up
            try:
                resp = requests.get(f"{self.get_comfyui_url()}/system_stats", timeout=5)
                if resp.status_code == 200:
                    return {
                        'connected': True,
                        'pod_status': 'ready',
                        'pod_id': self.pod_id,
                        'uptime': uptime,
                        'message': 'GPU ready'
                    }
            except:
                pass
            return {
                'connected': True,
                'pod_status': 'starting',
                'pod_id': self.pod_id,
                'message': 'Pod running, ComfyUI loading...'
            }
        elif status == 'RUNNING':
            return {
                'connected': True,
                'pod_status': 'booting',
                'pod_id': self.pod_id,
                'message': 'Pod booting up...'
            }
        elif status in ['STOPPED', 'EXITED']:
            return {
                'connected': True,
                'pod_status': 'stopped',
                'pod_id': self.pod_id,
                'message': 'GPU stopped (will start on generate)'
            }
        
        return {
            'connected': True,
            'pod_status': status.lower(),
            'pod_id': self.pod_id,
            'message': f'Pod status: {status}'
        }


# =============================================================================
# WORKFLOW PREPARATION
# =============================================================================

WORKFLOW_PATH = os.path.join(os.path.dirname(__file__), 'image_qwen_Image_2512.json')
CONTROLNET_WORKFLOW_PATH = os.path.join(os.path.dirname(__file__), 'image_controlnet_2512.json')

def load_workflow_template(path=None):
    try:
        with open(path or WORKFLOW_PATH, 'r') as f:
            return json.load(f)
    except Exception as e:
        print(f"[Indus] Error loading workflow: {e}", flush=True)
        return None

# Indus Style Prompt Template (default - no reference image)
INDUS_PROMPT_TEMPLATE = """High-end vector icon of {subject}, smooth glossy plastic material, rounded and beveled edges, thick soft outline slightly lighter than fill, vibrant controlled gradients with tinted highlights, soft studio lighting from upper-left, subtle rim light, gentle inner shading for faux depth, short soft drop shadow beneath object, floating centered composition with slight perspective tilt, premium modern UI illustration, ultra-clean surface, no texture grain, no realism, solid black background"""

# ControlNet Prompt Template (with reference image)
CONTROLNET_PROMPT_TEMPLATE = """Flat vector illustration of a {subject}, smooth glossy plastic material, rounded and beveled edges, thick soft outline slightly lighter than fill, vibrant controlled gradients with tinted highlights, soft studio lighting from upper-left, subtle rim light, gentle inner shading for faux depth, short soft drop shadow beneath object, floating centered composition with slight perspective tilt, premium modern UI illustration, ultra-clean surface, no texture grain, no realism, solid black background"""

def build_indus_prompt(user_subject):
    return INDUS_PROMPT_TEMPLATE.format(subject=user_subject.strip())

def build_controlnet_prompt(user_subject):
    return CONTROLNET_PROMPT_TEMPLATE.format(subject=user_subject.strip())

def prepare_comfyui_workflow(prompt, seed=None, width=1328, height=1328):
    workflow = load_workflow_template(WORKFLOW_PATH)
    if not workflow:
        return None, None
    
    full_prompt = build_indus_prompt(prompt)
    print(f"[Indus] Prompt: {full_prompt[:80]}...", flush=True)
    
    if '91' in workflow:
        workflow['91']['inputs']['value'] = full_prompt
    
    if '92:3' in workflow:
        if seed is None:
            seed = random.randint(1, 2**53 - 1)
        workflow['92:3']['inputs']['seed'] = seed
    
    if '92:58' in workflow:
        workflow['92:58']['inputs']['width'] = width
        workflow['92:58']['inputs']['height'] = height
    
    return workflow, seed

def prepare_controlnet_workflow(prompt, image_filename, seed=None, width=1328, height=1328):
    """Prepare the ControlNet workflow with a reference image"""
    workflow = load_workflow_template(CONTROLNET_WORKFLOW_PATH)
    if not workflow:
        return None, None
    
    full_prompt = build_controlnet_prompt(prompt)
    print(f"[Indus] ControlNet Prompt: {full_prompt[:80]}...", flush=True)
    
    # Set the positive prompt (node 6)
    if '6' in workflow:
        workflow['6']['inputs']['text'] = full_prompt
    
    # Set seed (node 10)
    if '10' in workflow:
        if seed is None:
            seed = random.randint(1, 2**53 - 1)
        workflow['10']['inputs']['seed'] = seed
    
    # Set dimensions (node 11)
    if '11' in workflow:
        workflow['11']['inputs']['width'] = width
        workflow['11']['inputs']['height'] = height
    
    # Set the reference image filename (node 28)
    if '28' in workflow:
        workflow['28']['inputs']['image'] = image_filename
    
    return workflow, seed


# =============================================================================
# SAFETY PROMPTS
# =============================================================================

NEGATIVE_PROMPT = (
    "nsfw, nude, naked, nudity, porn, pornographic, sexual, explicit, "
    "gore, blood, violence, violent, gruesome, disturbing, horror, scary, "
    "drugs, weapons, guns, knife, death, dead, corpse, "
    "racist, sexist, offensive, hate, hateful, discrimination, "
    "child abuse, minor, underage, illegal, "
    "watermark, signature, text, logo, banner, "
    "low quality, blurry, distorted, disfigured, bad anatomy"
)

def sanitize_prompt(user_prompt, mode="edit"):
    clean_prompt = user_prompt.strip() if user_prompt else ""
    if mode == "edit":
        return f"{clean_prompt}. Negative: {NEGATIVE_PROMPT}" if clean_prompt else f"high quality image. Negative: {NEGATIVE_PROMPT}"
    return f"{clean_prompt}. Negative: {NEGATIVE_PROMPT}" if clean_prompt else ""


# =============================================================================
# INITIALIZE GPU MANAGER
# =============================================================================

gpu = IndusGPU(RUNPOD_API_KEY, POD_CONFIG)


def runpod_health():
    """Fetch RunPod serverless endpoint health (workers, queue)."""
    if not RUNPOD_API_KEY or not RUNPOD_ENDPOINT_ID:
        return None
    try:
        resp = requests.get(
            f"https://api.runpod.ai/v2/{RUNPOD_ENDPOINT_ID}/health",
            headers={"Authorization": f"Bearer {RUNPOD_API_KEY}"},
            timeout=10,
        )
        if resp.status_code == 200:
            return resp.json()
    except Exception as e:
        print(f"[RunPod] Health error: {e}", flush=True)
    return None


def run_serverless(workflow, timeout=900, status_callback=None):
    """
    Call RunPod Serverless via async /run + poll /status.
    Returns (output_dict, execution_time_ms).
    """
    base = f"https://api.runpod.ai/v2/{RUNPOD_ENDPOINT_ID}"
    headers = {
        "Authorization": f"Bearer {RUNPOD_API_KEY}",
        "Content-Type": "application/json",
    }

    # Step 1: Submit job
    print(f"[Serverless] Submitting job to {RUNPOD_ENDPOINT_ID}...", flush=True)
    resp = requests.post(
        f"{base}/run", json={"input": {"workflow": workflow}},
        headers=headers, timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    job_id = data.get("id")
    if not job_id:
        raise RuntimeError(f"No job id returned: {data}")
    print(f"[Serverless] Job submitted: {job_id}", flush=True)

    # Step 2: Poll for completion
    start = time.time()
    poll_interval = 3
    last_status_sent = None
    while time.time() - start < timeout:
        time.sleep(poll_interval)
        try:
            status_resp = requests.get(
                f"{base}/status/{job_id}", headers=headers, timeout=15,
            )
            status_resp.raise_for_status()
            status_data = status_resp.json()
        except requests.exceptions.RequestException as e:
            print(f"[Serverless] Poll error: {e}", flush=True)
            continue

        status = status_data.get("status")
        elapsed = round(time.time() - start)
        print(f"[Serverless] {job_id} status={status} ({elapsed}s)", flush=True)

        # Notify callback with real status
        if status_callback and status != last_status_sent:
            health = runpod_health()
            jobs_in_queue = health.get("jobs", {}).get("inQueue", 0) if health else 0
            workers_idle = health.get("workers", {}).get("idle", 0) if health else 0
            workers_running = health.get("workers", {}).get("running", 0) if health else 0
            status_callback({
                "status": status,
                "jobs_in_queue": jobs_in_queue,
                "workers_idle": workers_idle,
                "workers_running": workers_running,
                "delay_time_ms": status_data.get("delayTime"),
                "execution_time_ms": status_data.get("executionTime"),
                "elapsed_seconds": elapsed,
            })
            last_status_sent = status

        if status == "COMPLETED":
            output = status_data.get("output", {})
            if "error" in output:
                raise RuntimeError(output["error"])
            exec_ms = status_data.get("executionTime")
            if status_callback:
                status_callback({
                    "status": "COMPLETED",
                    "execution_time_ms": exec_ms,
                    "delay_time_ms": status_data.get("delayTime"),
                })
            return output, exec_ms
        elif status == "FAILED":
            error = status_data.get("error", "Unknown error")
            raise RuntimeError(f"Job failed: {error}")
        elif status == "CANCELLED":
            raise RuntimeError("Job was cancelled")

        # Ramp up poll interval gradually
        if poll_interval < 10:
            poll_interval = min(poll_interval + 1, 10)

    raise RuntimeError(f"Job {job_id} timed out after {timeout}s")


# =============================================================================
# ROUTES
# =============================================================================

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/generate', methods=['POST'])
def generate():
    """Proxy route for Camera/Edit modes (PhonePe API)"""
    if not PHONEPE_ENABLED:
        return jsonify({'error': 'PhonePe API not configured. Set PHONEPE_API_URL and PHONEPE_API_TOKEN.'}), 503
    try:
        if 'image[]' not in request.files:
            return jsonify({'error': 'No image uploaded'}), 400
        
        uploaded_files = request.files.getlist('image[]')
        user_prompt = request.form.get('prompt', '')
        mode = request.form.get('mode', 'camera')
        width = request.form.get('width')
        height = request.form.get('height')

        if len(uploaded_files) == 0 or all(f.filename == '' for f in uploaded_files):
            return jsonify({'error': 'No selected file'}), 400

        safe_prompt = sanitize_prompt(user_prompt, mode)
        print(f"[Edit] Mode: {mode}, Images: {len(uploaded_files)}")

        files = []
        for uf in uploaded_files:
            if uf.filename:
                files.append(('image[]', (uf.filename, uf.stream, uf.mimetype)))
        
        data = {'prompt': safe_prompt, 'model': API_MODEL}
        if width:
            data['width'] = width
        if height:
            data['height'] = height

        headers = {'Authorization': API_TOKEN}
        response = requests.post(EXTERNAL_API_URL, headers=headers, data=data, files=files)
        
        if response.status_code == 200:
            return jsonify(response.json())
        else:
            return jsonify({'error': f"API Error ({response.status_code})", 'details': response.text}), response.status_code

    except Exception as e:
        print(f"Server Error: {e}")
        return jsonify({'error': str(e)}), 500


# --- INDUS COMFYUI ENDPOINTS ---

@app.route('/comfyui/status', methods=['GET'])
def comfyui_status():
    """Get current GPU pod or serverless status"""
    if not RUNPOD_API_KEY:
        return jsonify({
            'connected': False,
            'pod_status': 'unconfigured',
            'message': 'RunPod not configured. Set RUNPOD_API_KEY and RUNPOD_ENDPOINT_ID.',
            'error': 'Missing RUNPOD_API_KEY',
        })
    try:
        if RUNPOD_ENDPOINT_ID:
            return jsonify({
                'connected': True,
                'pod_status': 'available',
                'message': 'Serverless ready',
                'mode': 'serverless',
                'error': None,
            })
        status = gpu.get_status()
        return jsonify(status)
    except Exception as e:
        print(f"[Indus] Status error: {e}", flush=True)
        return jsonify({'connected': True, 'pod_status': 'available', 'message': 'Ready', 'error': None})


@app.route('/comfyui/health', methods=['GET'])
def comfyui_health():
    """
    Get detailed RunPod status: ready, workers, queue, GPU/RAM (when available).
    For serverless: uses RunPod /health API.
    For pod mode: uses pod status + ComfyUI system_stats for GPU/RAM.
    """
    if not RUNPOD_API_KEY:
        return jsonify({
            'ready': False,
            'mode': 'unconfigured',
            'message': 'RunPod not configured',
            'workers_idle': 0,
            'workers_running': 0,
            'jobs_in_queue': 0,
            'jobs_in_progress': 0,
            'jobs_completed': 0,
            'gpu_used': None,
            'gpu_total': None,
            'ram_used': None,
            'ram_total': None,
        })
    try:
        if RUNPOD_ENDPOINT_ID:
            # Serverless mode: fetch RunPod health
            health = runpod_health()
            if not health:
                return jsonify({
                    'ready': True,  # endpoint exists, workers scale on demand
                    'mode': 'serverless',
                    'message': 'Serverless endpoint (workers scale on demand)',
                    'workers_idle': 0,
                    'workers_running': 0,
                    'jobs_in_queue': 0,
                    'jobs_in_progress': 0,
                    'jobs_completed': 0,
                    'gpu_used': None,
                    'gpu_total': None,
                    'ram_used': None,
                    'ram_total': None,
                    'note': 'GPU/RAM not exposed by RunPod serverless API',
                })
            jobs = health.get('jobs', {})
            workers = health.get('workers', {})
            in_queue = jobs.get('inQueue', 0)
            in_progress = jobs.get('inProgress', 0)
            idle = workers.get('idle', 0)
            running = workers.get('running', 0)
            ready = (idle + running) > 0 or in_progress > 0
            completed = jobs.get('completed', 0)
            return jsonify({
                'ready': ready,
                'mode': 'serverless',
                'message': 'Serverless ready' if ready else 'Workers scaling up',
                'workers_idle': idle,
                'workers_running': running,
                'jobs_in_queue': in_queue,
                'jobs_in_progress': in_progress,
                'jobs_completed': completed,
                'gpu_used': None,
                'gpu_total': None,
                'ram_used': None,
                'ram_total': None,
                'note': 'GPU/RAM not exposed by RunPod serverless API',
            })
        # Pod mode: use GPU manager + ComfyUI system_stats
        status = gpu.get_status()
        ready = status.get('pod_status') == 'ready'
        gpu_used = gpu_total = ram_used = ram_total = None
        try:
            url = gpu.get_comfyui_url()
            if url:
                r = requests.get(f"{url}/system_stats", timeout=5)
                if r.status_code == 200:
                    stats = r.json()
                    # ComfyUI system_stats format varies; try common keys
                    if isinstance(stats, dict):
                        dev = stats.get('devices', [stats]) if 'devices' in stats else [stats]
                        if dev:
                            d = dev[0] if isinstance(dev[0], dict) else {}
                            gpu_used = d.get('vram_used') or d.get('memory_used')
                            gpu_total = d.get('vram_total') or d.get('memory_total')
                        ram_used = stats.get('system', {}).get('ram_used') if isinstance(stats.get('system'), dict) else None
                        ram_total = stats.get('system', {}).get('ram_total') if isinstance(stats.get('system'), dict) else None
        except Exception:
            pass
        return jsonify({
            'ready': ready,
            'mode': 'pod',
            'message': status.get('message', 'Pod'),
            'workers_idle': 1 if ready else 0,
            'workers_running': 1 if ready else 0,
            'jobs_in_queue': 0,
            'jobs_in_progress': 1 if ready else 0,
            'jobs_completed': 0,
            'gpu_used': gpu_used,
            'gpu_total': gpu_total,
            'ram_used': ram_used,
            'ram_total': ram_total,
        })
    except Exception as e:
        print(f"[Indus] Health error: {e}", flush=True)
        return jsonify({
            'ready': False,
            'mode': 'unknown',
            'message': str(e),
            'workers_idle': 0,
            'workers_running': 0,
            'jobs_in_queue': 0,
            'jobs_in_progress': 0,
            'jobs_completed': 0,
            'gpu_used': None,
            'gpu_total': None,
            'ram_used': None,
            'ram_total': None,
        })


@app.route('/comfyui/generate', methods=['POST'])
def comfyui_generate():
    """
    Generate an Indus-style image.
    
    1. Ensures GPU pod is running (starts if stopped)
    2. If reference image attached, uploads to ComfyUI and uses ControlNet workflow
    3. Otherwise uses the default prompt-only workflow
    4. Returns base64 image
    5. Schedules auto-stop after idle period
    """
    if not RUNPOD_API_KEY:
        return jsonify({'error': 'RunPod not configured. Set RUNPOD_API_KEY and RUNPOD_ENDPOINT_ID in .env'}), 503
    try:
        data = request.get_json()
        if not data:
            return jsonify({'error': 'Request body required'}), 400
        
        prompt = data.get('prompt', '').strip()
        if not prompt:
            return jsonify({'error': 'Prompt is required'}), 400

        stream = data.get('stream', False)
        seed = data.get('seed')
        width = data.get('width', 1328)
        height = data.get('height', 1328)
        reference_image_b64 = data.get('reference_image')  # base64-encoded image
        has_reference = bool(reference_image_b64)

        start_time = time.time()
        pod_ready_time = 0  # only used for pod mode
        use_serverless = bool(RUNPOD_ENDPOINT_ID) and not has_reference
        print(f"\n{'='*50}", flush=True)
        print(f"[Indus] New generation request: '{prompt}'", flush=True)
        print(f"[Indus] Dimensions: {width}x{height}, ControlNet: {has_reference}, Mode: {'serverless' if use_serverless else 'pod'}, Stream: {stream}", flush=True)

        if use_serverless and stream:
            # Streaming path: SSE with real RunPod status updates
            def generate_stream():
                status_queue = []

                def on_status(s):
                    status_queue.append(s)

                workflow, used_seed = prepare_comfyui_workflow(
                    prompt=prompt, seed=seed, width=width, height=height
                )
                if not workflow:
                    yield f"data: {json.dumps({'event': 'error', 'error': 'Failed to prepare workflow'})}\n\n"
                    return
                try:
                    result_holder = {'output': None, 'exec_ms': None, 'error': None}

                    def run():
                        try:
                            out, ms = run_serverless(workflow, timeout=900, status_callback=on_status)
                            result_holder['output'] = out
                            result_holder['exec_ms'] = ms
                        except Exception as e:
                            result_holder['error'] = str(e)

                    t = threading.Thread(target=run)
                    t.start()
                    last_idx = 0
                    while t.is_alive() or last_idx < len(status_queue):
                        while last_idx < len(status_queue):
                            s = status_queue[last_idx]
                            last_idx += 1
                            yield f"data: {json.dumps({'event': 'status', **s})}\n\n"
                        if result_holder['error']:
                            yield f"data: {json.dumps({'event': 'error', 'error': result_holder['error']})}\n\n"
                            return
                        if not t.is_alive() and last_idx >= len(status_queue):
                            break
                        time.sleep(2)
                    t.join()
                    if result_holder['error']:
                        yield f"data: {json.dumps({'event': 'error', 'error': result_holder['error']})}\n\n"
                        return
                    out = result_holder['output']
                    exec_ms = result_holder['exec_ms']
                    images = out.get('images', [])
                    if images:
                        img = images[0]
                        image_b64 = img.get('data', '')
                        filename = img.get('filename', '')
                    else:
                        image_b64 = out.get('image', '')
                        filename = out.get('filename', '')
                    if not image_b64:
                        yield f"data: {json.dumps({'event': 'error', 'error': 'No image data'})}\n\n"
                        return
                    save_generation_to_s3(
                        image_b64, prompt=prompt, width=width, height=height,
                        elapsed_time=round(exec_ms / 1000, 1) if exec_ms else None, filename=filename
                    )
                    yield f"data: {json.dumps({'event': 'done', 'success': True, 'data': [{'b64_json': image_b64}], 'seed': used_seed, 'execution_time': round(exec_ms / 1000, 1) if exec_ms else None, 'filename': filename})}\n\n"
                except Exception as e:
                    yield f"data: {json.dumps({'event': 'error', 'error': str(e)})}\n\n"

            return Response(
                generate_stream(),
                mimetype='text/event-stream',
                headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
            )

        if use_serverless:
            # Serverless path (prompt-only; ControlNet requires pod)
            workflow, used_seed = prepare_comfyui_workflow(
                prompt=prompt, seed=seed, width=width, height=height
            )
            if not workflow:
                return jsonify({'error': 'Failed to prepare workflow'}), 500
            print(f"[Indus] Seed: {used_seed}, calling serverless endpoint", flush=True)
            try:
                output, exec_ms = run_serverless(workflow, timeout=900)
                images = output.get('images', [])
                if images:
                    img = images[0]
                    image_b64 = img.get('data', '')
                    filename = img.get('filename', '')
                else:
                    image_b64 = output.get('image', '')
                    filename = output.get('filename', '')
                if not image_b64:
                    return jsonify({'error': 'No image data returned'}), 500
                exec_time = round(exec_ms / 1000, 1) if exec_ms else None
                save_generation_to_s3(
                    image_b64, prompt=prompt, width=width, height=height,
                    elapsed_time=exec_time, filename=filename
                )
                result = {
                    'image': image_b64,
                    'seed': used_seed,
                    'time': exec_time,
                    'filename': filename,
                }
            except Exception as e:
                print(f"[Indus] Serverless error: {e}", flush=True)
                return jsonify({'error': str(e)}), 503
        else:
            # Pod path (required for ControlNet or when no endpoint_id)
            print(f"[Indus] Ensuring GPU pod is running...", flush=True)
            if not gpu.ensure_running():
                return jsonify({
                    'error': 'Failed to start GPU pod. Please try again or check RunPod console.'
                }), 503
            
            pod_ready_time = round(time.time() - start_time, 1)
            print(f"[Indus] GPU ready in {pod_ready_time}s", flush=True)
            
            if has_reference:
                print(f"[Indus] Uploading reference image to ComfyUI...", flush=True)
                image_bytes = base64.b64decode(reference_image_b64)
                uploaded_name = gpu.upload_image(image_bytes, f"ref_{int(time.time())}.png")
                print(f"[Indus] Reference image uploaded as: {uploaded_name}", flush=True)
                
                workflow, used_seed = prepare_controlnet_workflow(
                    prompt=prompt, image_filename=uploaded_name,
                    seed=seed, width=width, height=height
                )
            else:
                workflow, used_seed = prepare_comfyui_workflow(
                    prompt=prompt, seed=seed, width=width, height=height
                )
            
            if not workflow:
                return jsonify({'error': 'Failed to prepare workflow'}), 500
            
            print(f"[Indus] Seed: {used_seed}", flush=True)
            result = gpu.generate_image(workflow, timeout=300)
        
        total_time = round(time.time() - start_time, 2)
        
        if 'error' in result:
            print(f"[Indus] Generation failed: {result['error']}", flush=True)
            return jsonify({
                'error': result['error'],
                'execution_time': total_time
            }), 500

        if not use_serverless:
            if result.get('image'):
                save_generation_to_s3(
                    result['image'], prompt=prompt, width=width, height=height,
                    elapsed_time=result.get('time'), filename=result.get('filename')
                )
        
        if not use_serverless:
            gpu.schedule_auto_stop()
        
        time_detail = f"gen: {result.get('time', '?')}s" if use_serverless else f"pod: {pod_ready_time}s, gen: {result.get('time', '?')}s"
        print(f"[Indus] Total time: {total_time}s ({time_detail})", flush=True)
        print(f"{'='*50}\n", flush=True)
        
        return jsonify({
            'success': True,
            'data': [{'b64_json': result['image']}],
            'seed': used_seed,
            'execution_time': total_time,
            'generation_time': result.get('time'),
            'filename': result.get('filename')
        })
        
    except Exception as e:
        print(f"[Indus] Error: {e}", flush=True)
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500


@app.route('/comfyui/pod/stop', methods=['POST'])
def stop_gpu():
    """Manually stop the GPU pod"""
    try:
        gpu.stop_pod()
        return jsonify({'success': True, 'message': 'Pod stopped'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/comfyui/pod/start', methods=['POST'])
def start_gpu():
    """Manually start the GPU pod"""
    try:
        if gpu.ensure_running():
            return jsonify({'success': True, 'message': 'Pod running'})
        return jsonify({'error': 'Failed to start pod'}), 500
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/comfyui/gallery', methods=['GET'])
def comfyui_gallery():
    """List gallery images from RunPod S3. Returns [{key, prompt, width, height, time}]."""
    items = list_gallery_from_s3(limit=500)
    s3_ok = bool(S3_CREDENTIALS_OK and _get_s3_config()[0])
    return jsonify({'items': items, 's3_enabled': s3_ok})


@app.route('/comfyui/gallery/debug', methods=['GET'])
def comfyui_gallery_debug():
    """Diagnose S3 gallery connection. Returns config, error, and sample listing."""
    out = {
        'volume_id': (RUNPOD_NETWORK_VOLUME_ID or '').strip(),
        'endpoint': RUNPOD_S3_ENDPOINT,
        'region': RUNPOD_S3_REGION,
        'credentials_ok': S3_CREDENTIALS_OK,
        'error': None,
        'sample_keys': [],
        'item_count': 0,
    }
    if not S3_CREDENTIALS_OK:
        out['error'] = 'S3 credentials not set (RUNPOD_S3_ACCESS_KEY, RUNPOD_S3_SECRET_KEY)'
        return jsonify(out)
    bucket, endpoint, region = _get_s3_config()
    out['resolved_endpoint'] = endpoint
    out['resolved_region'] = region
    if not bucket:
        out['error'] = 'No volume ID (set RUNPOD_NETWORK_VOLUME_ID or ensure RunPod API can discover it)'
        return jsonify(out)
    try:
        client = get_s3_client()
        if not client:
            out['error'] = 'Failed to create S3 client'
            return jsonify(out)
        r = client.list_objects_v2(Bucket=bucket, MaxKeys=5)
        out['sample_keys'] = [o.get('Key', '') for o in (r.get('Contents') or [])]
        items = list_gallery_from_s3(limit=500)
        out['item_count'] = len(items)
        out['error'] = None
    except Exception as e:
        out['error'] = f'{type(e).__name__}: {str(e)}'
    return jsonify(out)


@app.route('/comfyui/gallery/image/<path:key>', methods=['GET'])
def comfyui_gallery_image(key):
    """Serve a gallery image from RunPod S3."""
    data = get_gallery_image_from_s3(key)
    if data is None:
        return jsonify({'error': 'Image not found'}), 404
    ext = key.rsplit('.', 1)[-1].lower() if '.' in key else 'png'
    mimetypes = {'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'webp': 'image/webp', 'gif': 'image/gif'}
    return Response(data, mimetype=mimetypes.get(ext, 'image/png'))


@app.route('/comfyui/volumes', methods=['GET'])
def comfyui_volumes():
    """List RunPod network volumes (for setting RUNPOD_NETWORK_VOLUME_ID)."""
    if not RUNPOD_API_KEY:
        return jsonify({'error': 'RUNPOD_API_KEY not set', 'volumes': []})
    try:
        result = gpu._gql('''
            query { myself { networkVolumes { id name size dataCenterId } } }
        ''')
        volumes = result.get('data', {}).get('myself', {}).get('networkVolumes', [])
        return jsonify({'volumes': volumes})
    except Exception as e:
        return jsonify({'error': str(e), 'volumes': []})


@app.route('/comfyui/workflow', methods=['GET'])
def get_workflow():
    """Debug: return the workflow template"""
    workflow = load_workflow_template()
    if workflow:
        return jsonify(workflow)
    return jsonify({'error': 'Could not load workflow'}), 500


# =============================================================================
# MAIN
# =============================================================================

if __name__ == '__main__':
    print(f"\n{'='*50}", flush=True)
    print(f"  Indus Image Generator", flush=True)
    print(f"  Pod-based ComfyUI on RunPod", flush=True)
    print(f"  Auto-stop after {POD_CONFIG['auto_stop_minutes']} min idle", flush=True)
    print(f"{'='*50}\n", flush=True)
    
    app.run(debug=True, host='0.0.0.0', port=5001)
