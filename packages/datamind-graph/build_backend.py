"""Prepare generated package files before delegating to setuptools."""

import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from setuptools import build_meta


PROJECT = Path(__file__).resolve().parent
PACKAGE = PROJECT / "src" / "datamind_graph"
TOKENIZER = PACKAGE / "capabilities" / "graph" / "tokenizer_assets" / "tokenizer.json"
TOKENIZER_URL = (
    "https://huggingface.co/BAAI/bge-large-en-v1.5/resolve/"
    "d4aa6901d3a41ba39fb536a557fa166f842b0e09/tokenizer.json"
)
TOKENIZER_SIZE = 711396
TOKENIZER_SHA256 = "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66"


def write_generated_file(destination, content):
    if destination.is_file() and destination.read_bytes() == content:
        return
    with NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
        temporary_path = Path(stream.name)
        try:
            stream.write(content)
            stream.close()
            temporary_path.replace(destination)
        finally:
            temporary_path.unlink(missing_ok=True)


def prepare_build():
    # Both wheels use the same storage implementation. An unpacked sdist
    # already carries the copy made from the repository's canonical source.
    source = PROJECT.parent.parent / "datamind" / "workspace_graph.py"
    store = PACKAGE / "_workspace_graph.py"
    if source.is_file():
        write_generated_file(store, source.read_bytes())
    elif not store.is_file():
        raise FileNotFoundError("Build DataMind Graph from the repository root checkout or a source distribution.")

    if TOKENIZER.is_file():
        data = TOKENIZER.read_bytes()
    else:
        try:
            with urlopen(TOKENIZER_URL, timeout=60) as response:
                data = response.read(TOKENIZER_SIZE + 1)
        except OSError as error:
            raise RuntimeError("Building from a checkout requires access to the pinned Hugging Face tokenizer.") from error
    if len(data) != TOKENIZER_SIZE or hashlib.sha256(data).hexdigest() != TOKENIZER_SHA256:
        raise ValueError("DataMind Graph tokenizer failed SHA-256 verification.")
    write_generated_file(TOKENIZER, data)


get_requires_for_build_wheel = build_meta.get_requires_for_build_wheel
get_requires_for_build_sdist = build_meta.get_requires_for_build_sdist
get_requires_for_build_editable = build_meta.get_requires_for_build_editable
prepare_metadata_for_build_wheel = build_meta.prepare_metadata_for_build_wheel
prepare_metadata_for_build_editable = build_meta.prepare_metadata_for_build_editable


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    prepare_build()
    return build_meta.build_wheel(wheel_directory, config_settings, metadata_directory)


def build_sdist(sdist_directory, config_settings=None):
    prepare_build()
    return build_meta.build_sdist(sdist_directory, config_settings)


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    prepare_build()
    return build_meta.build_editable(wheel_directory, config_settings, metadata_directory)
