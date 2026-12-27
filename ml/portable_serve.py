"""Inference-only entrypoint: ONNX graphs, no vulnerable training runtime."""
import os
from pathlib import Path
from .serve import create_app
from .portable import load_active,fingerprint,inspect_portable
from .runtime import read_key
def app():
    return create_app(Path(os.environ["ML_REGISTRY"]),read_key(),loader=load_active,signature=fingerprint,inspector=inspect_portable)
