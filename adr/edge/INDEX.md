# ADR index: edge

| File | Question | Status |
|---|---|---|
| [platform-raspberry-pi-os.md](platform-raspberry-pi-os.md) | Which OS release and Python version are pinned for all experiments? | Accepted |
| [detector-yolov8n-onnx-ncnn.md](detector-yolov8n-onnx-ncnn.md) | Which runtime, input size and precision, and is motion gating used? | Accepted: NCNN, FP32, 320x256 |
| [capture-inference-pipeline.md](capture-inference-pipeline.md) | How do frames flow from camera to decision, and where is FPS measured? | Accepted |
| [local-parts.md](local-parts.md) | How are the button, LED, audio devices and servos driven, and what happens when one fails? | Accepted |
| [incident-check-in.md](incident-check-in.md) | How does the device ask after a fall, and decide between "I'm OK" and an alert? | Accepted; speech only after its test |
| pan-tilt-control-and-tracking.md | How do manual control and auto-tracking work, and what does detection do while the camera moves? | Open, scope answered |
| power-and-power-measurement.md | How is power supplied and measured? | Open |
| audio-hardware-i2s-or-usb.md | USB speakerphone, or MAX98357A + INMP441? | Answered (INMP441 + MAX98357A), ADR awaiting approval |
| filesystem-resilience.md | How do the SD card and logs survive power cuts without a UPS? | Open |
