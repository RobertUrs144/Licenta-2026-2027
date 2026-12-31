# Detector: YOLOv8n runtime, input size and precision

- **Status:** Accepted (input size provisional until M3)
- **Date:** 2026-12-30
- **Approved by user:** the benchmark method and rules below, 2026-12-30; NCNN at 320x256 as the working choice, 2027-01-01
- **Objectives affected:** O2 (indirectly O1, O3, O5 and O6 through CPU load)

## Question
Which runtime and input size run YOLOv8n on the Pi 5, and how are the candidates compared fairly? Needed before the detection logic of M3.

## Options
| Option | For | Against |
|---|---|---|
| ONNX Runtime, FP32 | One model file; already installed | Speed on this Pi: to be measured |
| NCNN, FP32 | Built for ARM CPUs; used on the Pi 5 in Paper 03 | FP16 must be turned off explicitly; extra conversion step |
| Larger input (640) | Keeps more detail | More computation; FPS to be measured |
| Smaller input (480, 416, 320) | Less computation | Possible accuracy loss, to be measured in M3 |

## Decision
NCNN, FP32, input 320x256, as the working choice until M3. M3 compares its accuracy with 416x320 before the size becomes final. The user decides.

## Rules
- M2 uses the official pretrained YOLOv8n (COCO), person class only, FP32.
- Input is rectangular: 640x480, 480x384, 416x320 and 320x256. Comparisons with published results state the input shape.
- NCNN runs with all FP16 and BF16 options off; the effective options are recorded.
- Both runtimes share preparation, overlap removal, thresholds and thread count.
- Each run uses a new process. Warm-up frames are stored but excluded.
- FPS follows `capture-inference-pipeline.md`. Inference latency is never converted to FPS.
- No timing before both runtimes pass the correctness check for the same model checksums.
- Compared runs share commit, scenario, models, kernel and package versions.
- Aborted and invalid runs are kept and listed.
- There is no cooler. Runs in which the Pi slows down from heat are valid and clearly marked; temperature, clock and throttling are sampled in every run. Undervoltage makes a run invalid. (Approved by user, 2026-12-30)
- Results with and without a cooler are never mixed in one series.
- M2 results are not the O2 acceptance result: no audio runs, and runs last 60 s.

## Evidence
- Target (`docs/evaluare.md`): FPS >= 15 in at least 95% of 1 s windows.
- Paper 03 (`docs/literatura.md`): YOLOv8n FP32 with NCNN on the Pi 5, 118 ms per iteration.
- Series `m2-a` (`results/derived/m2-detector/m2-a.json`, 24 valid runs, 3 per configuration, commit ef4c9bd, no cooler). Mean FPS of each run, lowest to highest:

| Input | NCNN | ONNX Runtime | Target met |
|---|---|---|---|
| 640x480 | 6.4 | 5.8-5.9 | no |
| 480x384 | 10.8 | 9.3-9.4 | no |
| 416x320 | 13.9-14.9 | 12.5-12.6 | no (at best 70% of windows) |
| 320x256 | 22.7-23.9 | 21.4-21.9 | yes, 100% of windows in all 6 runs |

- Every run was slowed down by heat: median clock 1500 MHz of 2400 MHz in 23 of 24 runs, highest temperature 90.8 C. The results describe the Pi without a cooler.
- `ncnn-416` repetition 1 was the first run and started at 56.8 C; the others started at 62.8-65.0 C.
- `ncnn-480` repetition 1: no person was detected in 139 of 647 frames, in two stretches of about 6 s; cause unknown. Its FPS matches the other repetitions, so it is kept.
- Accuracy per input size: to be measured (M3).

## Consequences
- M3 reuses `src/edge/vision/detector.py`.
- One converted model is needed per runtime and input size.
- `docs/proiect.md` (O2) says "quantized YOLOv8-nano"; M2 is FP32 and quantization is decided in M3.

## Open questions
- Final input size (320x256 or 416x320), after the accuracy comparison in M3.
- Thread count: 4 was used in M2; other values are not measured, and voice needs CPU time as well.
- Is motion gating used, and how do gated windows count for FPS?
- FP16 and INT8 (M3).
