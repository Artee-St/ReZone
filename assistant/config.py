"""Application configuration, paths, and environment validation."""
import os
from pathlib import Path

# Project root is the coursework directory
ROOT = Path(__file__).resolve().parent.parent
WORKSPACES_DIR = ROOT / "workspaces"
EXPORTS_DIR = ROOT / "exports"
MODELS_DIR = ROOT / "models"
METADATA_FILE = WORKSPACES_DIR / "metadata.json"

# Register nvidia CUDA 12 DLL directory so ctranslate2 / faster-whisper can find
# cublas64_12.dll etc. on Windows.
_nvidia_dll_dirs = []
# Scan pip-installed nvidia packages in the current Python environment
import sys as _sys
for _p in _sys.path:
    if _p and os.path.isdir(_p):
        _cand = Path(_p) / "nvidia"
        if _cand.is_dir():
            _nvidia_dll_dirs.extend([
                str(d) for d in sorted(_cand.glob("*/bin")) if d.is_dir()
            ])
for _d in _nvidia_dll_dirs:
    if hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(_d)
        except OSError:
            pass
    os.environ["PATH"] = _d + os.pathsep + os.environ.get("PATH", "")

# Model paths / names
WHISPER_MODEL = "small.en"
WHISPER_DEVICE = "cpu"
WHISPER_COMPUTE_TYPE = "int8"

EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"

# GGUF model — user must place this in models/
LLM_MODEL_FILE = MODELS_DIR / "Qwen3-8B-Q4_K_M.gguf"
LLM_N_GPU_LAYERS = 999  # large enough to offload all layers to GPU
LLM_N_CTX = 4096

# Agnes AI API (OpenAI-compatible)
AGNES_API_ENDPOINT = os.environ.get(
    "AGNES_API_ENDPOINT", "https://apihub.agnes-ai.com/v1/chat/completions"
)
AGNES_API_KEY = os.environ.get("AGNES_API_KEY", "yourkey")
AGNES_MODEL = os.environ.get("AGNES_MODEL", "agnes-2.0-flash")

# Audio
SAMPLE_RATE = 16000
VAD_SILENCE_THRESHOLD = 1.5       # seconds of silence to split segment
CHUNK_MAX_DURATION = 60.0         # max seconds before forcing a chunk
WHISPER_LOGPROB_THRESHOLD = -1.0  # segments with avg log-prob below this are discarded (more negative = lower confidence)

# Chroma
CHROMA_PERSIST_DIR = WORKSPACES_DIR
MAX_CHUNKS_PER_WORKSPACE = 500
CHUNK_WARN_THRESHOLD = 0.8        # warn at 80% of max

# RAG
RETRIEVAL_TOP_K_PER_COLLECTION = 5  # caller should clamp to min(k, collection_size)
RETRIEVAL_MERGED_TOP_K = 8

# TUI
TUI_SIDEBAR_WIDTH = 22
TUI_REFRESH_INTERVAL = 0.5       # status bar refresh in seconds

def ensure_directories() -> None:
    """Create required directories if they don't exist."""
    WORKSPACES_DIR.mkdir(parents=True, exist_ok=True)
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)

def _check_cuda() -> bool:
    """Check whether CUDA GPU acceleration is available.

    Tries multiple backends because faster-whisper uses CTranslate2 (not
    PyTorch) for GPU inference. Returns True if ANY backend sees CUDA.
    """
    # 1. nvidia-smi — definitive hardware check
    import subprocess
    try:
        subprocess.run(
            ["nvidia-smi"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=True,
        )
        nvidia_smi_ok = True
    except (FileNotFoundError, subprocess.CalledProcessError):
        nvidia_smi_ok = False

    # 2. PyTorch CUDA (for sentence-transformers embeddings)
    try:
        import torch
        torch_cuda = torch.cuda.is_available()
    except ImportError:
        torch_cuda = False

    # 3. CTranslate2 CUDA (for faster-whisper ASR)
    try:
        import ctranslate2
        ctranslate2_cuda = ctranslate2.get_cuda_device_count() > 0
    except (ImportError, Exception):
        ctranslate2_cuda = False

    return nvidia_smi_ok or torch_cuda or ctranslate2_cuda


def validate_environment() -> list[str]:
    """Check that all required models and hardware are available. Returns list of warnings."""
    ensure_directories()  # ensure paths exist before checking files
    warnings = []
    try:
        import sounddevice as sd
        devices = sd.query_devices()
        if not any(d['max_input_channels'] > 0 for d in devices):
            warnings.append("No input audio device found — live recording unavailable")
    except Exception:
        warnings.append("sounddevice failed to initialize — live recording unavailable")

    if not LLM_MODEL_FILE.exists():
        warnings.append(f"LLM model not found at {LLM_MODEL_FILE} — Q&A will not work")

    # Check whether the embedding model is cached (requires internet on first run)
    try:
        from huggingface_hub import try_to_load_from_cache
        from sentence_transformers import SentenceTransformer
        # BAAI/bge-small-en-v1.5 uses models--BAAI--bge-small-en-v1.5 in HF cache
        # bge-small-en-v1.5 ships as safetensors, not .bin
        cached = try_to_load_from_cache(EMBEDDING_MODEL, "model.safetensors")
        if not cached:
            cached = try_to_load_from_cache(EMBEDDING_MODEL, "pytorch_model.bin")
        if not cached:
            warnings.append(
                f"Embedding model {EMBEDDING_MODEL} not cached — "
                "first run requires internet to download (~133 MB)"
            )
    except ImportError:
        pass  # huggingface_hub not installed separately; try below
    except Exception:
        # Fallback: try a quick load to trigger download warning
        pass

    if not _check_cuda():
        warnings.append(
            "CUDA not available — ASR and embeddings will run on CPU (slow). "
            "Install CUDA-enabled PyTorch: "
            "pip install torch --index-url https://download.pytorch.org/whl/cu121"
        )

    return warnings
