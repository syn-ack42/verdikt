import io
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image

from verdikt.inference.embedder import SentenceTransformerEmbedder

pytestmark = pytest.mark.infra


@pytest.fixture(scope="module")
def embedder():
    return SentenceTransformerEmbedder()


def test_embed_returns_correct_shape(embedder):
    result = embedder.embed(["hello", "world"])
    assert result.shape == (2, embedder.dimension)


def test_embed_single_input(embedder):
    result = embedder.embed(["one sentence"])
    assert result.shape == (1, embedder.dimension)


def test_dimension_matches_output(embedder):
    result = embedder.embed(["test"])
    assert result.shape[1] == embedder.dimension


def test_embed_dtype_is_float32(embedder):
    result = embedder.embed(["test"])
    assert result.dtype == np.float32


def test_embed_bytes_are_decoded_as_images():
    # Bytes always mean an image, for CLIP models; text models get strings.
    png = io.BytesIO()
    Image.new("RGBA", (4, 3)).save(png, "PNG")
    with patch("verdikt.inference.embedder.SentenceTransformer") as model:
        model.return_value.encode.return_value = np.zeros((1, 8))
        result = SentenceTransformerEmbedder().embed([png.getvalue()])

    image = model.return_value.encode.call_args.args[0][0]
    assert (image.size, image.mode) == ((4, 3), "RGB")
    assert result.dtype == np.float32


def test_embed_rejects_bytes_that_are_not_an_image():
    with patch("verdikt.inference.embedder.SentenceTransformer"):
        with pytest.raises(ValueError, match="Failed to decode image bytes"):
            SentenceTransformerEmbedder().embed([b"hello world"])


def test_model_name_property(embedder):
    assert embedder.model_name == "all-MiniLM-L6-v2"
