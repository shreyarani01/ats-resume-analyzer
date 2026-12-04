import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
import httpx
import numpy as np
import puremagic

load_dotenv()

from backend.api.routes import router
from backend.core.config import (
    ALLOWED_ORIGINS,
    APP_DESCRIPTION,
    APP_TITLE,
    APP_VERSION,
    SENTENCE_TRANSFORMER_MODEL,
    SPACY_MODEL_PRIMARY,
    SPACY_MODEL_SECONDARY,
)

logger = logging.getLogger("ats_resume_scorer")


def validate_and_extract_file(file_bytes: bytes, filename: str) -> bool:
    """Validate file type using puremagic with fallback to file extension check."""
    if not file_bytes:
        raise ValueError("Uploaded file is empty.")

    filename_lower = filename.lower()
    valid_extensions = (".pdf", ".docx", ".doc")

    try:
        # puremagic.from_string returns list of 4-element tuples: [(ext, mime, name, confidence), ...]
        matches = puremagic.from_string(file_bytes)
        if matches:
            detected_exts = [match[0].lower() for match in matches if match[0]]
            if any(ext in (".pdf", ".docx", ".doc") for ext in detected_exts):
                return True
    except puremagic.PureError:
        logger.warning(f"puremagic header detection failed for {filename}. Falling back to extension check.")

    # Fallback to extension check
    if filename_lower.endswith(valid_extensions):
        return True

    raise ValueError("Unsupported or corrupted file format. Please upload a PDF or DOCX file.")


# Hugging Face Free API setup to replace local PyTorch/SentenceTransformers
HF_TOKEN = os.getenv("HF_TOKEN")
model_identifier = SENTENCE_TRANSFORMER_MODEL.split('/')[-1] if '/' in SENTENCE_TRANSFORMER_MODEL else SENTENCE_TRANSFORMER_MODEL
HF_API_URL = f"https://api-inference.huggingface.co/pipeline/feature-extraction/{SENTENCE_TRANSFORMER_MODEL}"

# Live Streamlit App URL for OAuth redirects
FRONTEND_URL = os.getenv("FRONTEND_URL", "https://pubnp3sbcbnnwu.streamlit.app").rstrip("/")

ALLOWED_ORIGINS = [
    FRONTEND_URL,
    "http://localhost:8501",
    "http://127.0.0.1:8501",
]

app = FastAPI()

class HuggingFaceEmbedder:
    """Lightweight API client for embeddings matching SentenceTransformer output structure."""

    def __init__(self, model_url: str, token: str | None = None):
        self.model_url = model_url
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    def encode(self, sentences, show_progress_bar=False, convert_to_numpy=True, normalize_embeddings=True):
        is_single = isinstance(sentences, str)
        if is_single:
            sentences = [sentences]

        with httpx.Client(timeout=60.0) as client:
            response = client.post(
                self.model_url,
                headers=self.headers,
                json={"inputs": sentences, "options": {"wait_for_model": True}},
            )
            response.raise_for_status()
            data = response.json()

        arr = np.asarray(data, dtype=np.float32)

        # The feature-extraction API may return token vectors shaped as
        # (batch, tokens, dimensions), rather than one sentence vector. Pool
        # tokens so comparing texts of different lengths remains well-defined.
        if arr.ndim == 3:
            arr = arr.mean(axis=1)
        elif is_single and arr.ndim == 2:
            # A single input may be returned as either (1, dimensions) or
            # (tokens, dimensions), depending on the inference endpoint.
            arr = arr[0] if arr.shape[0] == 1 else arr.mean(axis=0)

        if normalize_embeddings:
            norm = np.linalg.norm(arr, axis=-1, keepdims=True)
            norm = np.where(norm == 0, 1.0, norm)
            arr = arr / norm

        if convert_to_numpy:
            return arr
        return arr.tolist()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("starting ATS Resume Analyser API.......")
    import spacy

    primary_model = (SPACY_MODEL_PRIMARY or "en_core_web_sm").strip('\'"')
    secondary_model = (SPACY_MODEL_SECONDARY or "en_core_web_sm").strip('\'"')

    logger.info(f"Loading spaCy NLP model: {primary_model}")

    try:
        app.state.nlp = spacy.load(primary_model)
        logger.info(f"Loaded {primary_model}")
    except OSError:
        logger.warning(f"{primary_model} not found - falling back to {secondary_model}")
        try:
            app.state.nlp = spacy.load(secondary_model)
            logger.info(f"Loaded {secondary_model} (fallback)")
        except OSError:
            logger.warning("Fallback model failed. Defaulting to 'en_core_web_sm'")
            app.state.nlp = spacy.load("en_core_web_sm")

    logger.info(f"Connecting to Hugging Face Embedder: {SENTENCE_TRANSFORMER_MODEL}")
    app.state.embedder = HuggingFaceEmbedder(HF_API_URL, HF_TOKEN)
    logger.info("Embedder ready via Hugging Face API")

    logger.info("ALL models loaded. API is ready to serve requests")

    yield

    logger.info("shutting down the api!!")


app = FastAPI(
    title=APP_TITLE,
    description=APP_DESCRIPTION,
    version=APP_VERSION,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    telemetry={"tracing": False, "metrics": False, "logs": False},
)

# Fix CORS Settings for Browser Fetch Requests
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
async def root():
    return {"status": "online", "message": "ATS Resume Analyzer API is running!"}


@app.get("/auth/callback")
async def auth_callback(request: Request):
    """Catch OAuth callback parameters and redirect back to Streamlit UI."""
    query_params = str(request.query_params)
    redirect_url = (
        f"{FRONTEND_URL}?{query_params}"
        if query_params
        else FRONTEND_URL
    )
    return RedirectResponse(url=redirect_url)


app.include_router(router)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "backend.main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
    )
