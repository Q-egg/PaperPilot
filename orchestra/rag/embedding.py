"""Local E5 embeddings. The caller supplies the model directory."""

from threading import Lock

import numpy as np


class Encoder:
    def __init__(self, root):
        import onnxruntime as ort
        from tokenizers import Padding, Tokenizer, Truncation

        ort.disable_telemetry_events()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(root / "model_quantized.onnx"), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        tokenizer = Tokenizer.from_file(root / "tokenizer.json")
        tokenizer.truncation = Truncation(512)
        tokenizer.padding = Padding(pad_id=1, pad_token="<pad>")
        self.tokenizer = tokenizer.compile()
        self.lock = Lock()

    def encode(self, texts, *, query=False):
        prefix = "query: " if query else "passage: "
        vectors = []
        # Bound peak attention memory. The model runs entirely in the caller's process.
        with self.lock:
            for start in range(0, len(texts), 8):
                tokens = self.tokenizer.encode_batch([prefix + s for s in texts[start : start + 8]])
                params = {
                    name: np.asarray([getattr(t, attr) for t in tokens], dtype=np.int64)
                    for name, attr in (
                        ("input_ids", "ids"),
                        ("attention_mask", "attention_mask"),
                        ("token_type_ids", "type_ids"),
                    )
                }
                features = self.session.run(["last_hidden_state"], params)[0]
                mask = params["attention_mask"][..., None].astype(np.float32)
                mean = (features * mask).sum(axis=1) / mask.sum(axis=1).clip(min=1)
                mean /= np.linalg.norm(mean, axis=1, keepdims=True).clip(min=1e-12)
                if not np.isfinite(mean).all() or mean.shape[1] != 384:
                    raise ValueError("Invalid embedding")
                vectors.extend(mean.tolist())
        return vectors
