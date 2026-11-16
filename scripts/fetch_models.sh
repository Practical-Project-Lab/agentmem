#!/bin/bash
# Download bge-m3 and bge-reranker-v2-m3 into ./models (about 4.5 GB) over plain resumable HTTP (no extra packages).
# Without this, sentence-transformers downloads them from Hugging Face on first use.
set -u
mkdir -p "$(dirname "$0")/../models" && cd "$(dirname "$0")/../models"
get() { mkdir -p "$(dirname "$2")"; for i in 1 2 3 4 5 6; do curl -s -L -C - --retry 5 --retry-delay 5 -o "$2" "https://huggingface.co/$1/resolve/main/$3" && return 0; sleep 10; done; echo "FAIL $1/$3"; }
for f in config.json config_sentence_transformers.json modules.json 1_Pooling/config.json sentence_bert_config.json sentencepiece.bpe.model special_tokens_map.json tokenizer.json tokenizer_config.json pytorch_model.bin; do get BAAI/bge-m3 "bge-m3/$f" "$f"; done
for f in config.json sentencepiece.bpe.model special_tokens_map.json tokenizer.json tokenizer_config.json model.safetensors; do get BAAI/bge-reranker-v2-m3 "bge-reranker-v2-m3/$f" "$f"; done
du -sh bge-m3 bge-reranker-v2-m3
