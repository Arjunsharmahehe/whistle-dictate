# Vendored Unfiller runtime

Minimal Torch-free ONNX runtime copied from Unfiller commit `004f4e3`
(`develop`) for bundled use by whistle-dictate. Source: Apache-2.0; see
`LICENSE` in this directory. The model weights in
`whistle_dictate/models/unfiller/` come from `models/minilm-quality-v2/onnx`
(int8 encoder plus pruned tokenizer).
