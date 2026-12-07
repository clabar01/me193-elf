# llama-bench on AirFour (2026-12-07)

`llama-bench -m qwen2.5-0.5b-instruct-q4_k_m.gguf -m Llama-3.2-1B-Instruct-Q4_K_M.gguf -p 512 -n 128 -t 4 -r 3 -o md`, CPU backend, 4 threads.

| model                          |       size |     params | backend    | threads |            test |                  t/s |
| ------------------------------ | ---------: | ---------: | ---------- | ------: | --------------: | -------------------: |
| qwen2 1B Q4_K - Medium         | 462.96 MiB |   630.17 M | CPU        |       4 |           pp512 |         16.33 ± 0.06 |
| qwen2 1B Q4_K - Medium         | 462.96 MiB |   630.17 M | CPU        |       4 |           tg128 |         10.57 ± 0.11 |
| llama 1B Q4_K - Medium         | 762.81 MiB |     1.24 B | CPU        |       4 |           pp512 |          6.91 ± 0.00 |
| llama 1B Q4_K - Medium         | 762.81 MiB |     1.24 B | CPU        |       4 |           tg128 |          3.92 ± 0.05 |

build: 0570c9701 (12993)
