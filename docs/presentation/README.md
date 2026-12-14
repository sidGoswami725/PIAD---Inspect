# Final Project Elective presentation

- [PIAD_Inspect_Final_Presentation.pptx](PIAD_Inspect_Final_Presentation.pptx): editable slides (16 slides, speaker
  notes on every slide). The charts are native PowerPoint charts, so you can edit their values in PowerPoint.
- [PIAD_Inspect_Final_Presentation.pdf](PIAD_Inspect_Final_Presentation.pdf): the same slides as a PDF.

The presentation covers the research behind this repository: the first supervised approach, the PIAD dataset and its
audit, the anomaly-detection method, PaDiM vs PatchCore, the EfficientAD-S edge pilot, thresholds, viewpoints and
lighting, the edge-cloud routing, the system validation and the limitations. The web application gets one slide.

## Where the numbers come from

| Slides | Source |
|---|---|
| Initial approach (3) | weekly reports, weeks 2–3 (MobileNetV3-Small / ResNet-50 on Casting and KolektorSDD2) |
| Dataset (4) | counted from the PIAD files: 11,264 images, 6,237 training, 895 good and 4,132 defective test images. Defect types come from the test folder names, with spelling variants merged (for example `Stains`/`stain`) |
| Audit, method, metrics (5–6) | weekly report, week 5 |
| PaDiM vs PatchCore (7) | weekly report, week 6 (mean over categories and 3 seeds; Real image AUROC excludes Lamp) |
| EfficientAD-S, thresholds, lighting (8–10) | weekly reports, weeks 6–8, and the follow-up experiments of December 2026 (production checkpoints re-scored on the CPU; nothing retrained, no threshold changed) |
| Routing (11) | weekly report, week 8, and `configs/app/` in this repository |
| Per-category AUROC (12) | stored image scores of the production PatchCore models (seed 0, corrected protocol) |
| Validation (13) | weekly reports, weeks 8–9, and [RELEASE_VERIFICATION.md](../../RELEASE_VERIFICATION.md) |

`figures/valve_b0_score_distribution.png` (slide 9) is a histogram of PatchCore scores on Real/CL/01Valve. It contains
no dataset images. The slides contain no PIAD images, because no licence was found for the dataset.

## To complete before presenting

- Title slide: add the guide's name.
