# OC Optimize

OC Optimize is an experiment runner and dashboard based on [NVOC v0.3.1-alpha.1](https://github.com/Skyworks-Neo/nvoc/tree/v0.3.1-alpha.1). The target is a Windows 11 x64 RTX 3070 Founders Edition with a GA104 GPU, Samsung 8 GB GDDR6 and NVIDIA driver 617.42.

## Run the simulator

Use Python 3.11 or newer. The simulator and dashboard use the Python standard library.

```text
git clone https://github.com/jonathantrapp/OC_Optimize.git
cd OC_Optimize
python -m oc_optimize simulate
python -m oc_optimize report --out out
python -m oc_optimize dashboard
```

Open [the local dashboard](http://127.0.0.1:3000/) after starting it. Keep it open in a second terminal while a scan is running to see live progress. The report includes voltage-frequency CSV, raw sample JSON, characterization Markdown and JSON profiles. All simulated artifacts carry simulation provenance and the profiles are data files with no apply action.

```text
python -m oc_optimize --db experiments.sqlite3 simulate --seed 3070 --joint-trials 28
python -m oc_optimize --db experiments.sqlite3 simulate --resume EXPERIMENT_ID
python -m oc_optimize --db experiments.sqlite3 report --id EXPERIMENT_ID --out out/run
python -m unittest discover -s tests -v
```

Simulation limits can be tightened with `--board-w`, `--core-c`, `--hotspot-c`, `--voltage-mv`, `--max-core-mhz` and `--max-memory-mhz`. The operating defaults are 220 W, 80 °C core, 95 °C hotspot when available and zero additional voltage boost. The 1,050 mV maximum is a simulator grid bound. There is no firmware change, kernel power-limit bypass or startup profile application.

## Supervised Windows validation

Start with read-only inspection and a stock CUDA workload from the pinned NVOC build. One-off clock trials and a bounded hardware campaign require explicit supervision. They use driver-reported P0 offsets with a maximum of +30 MHz core and +200 MHz memory in NVAPI clock units. The campaign leaves the factory voltage-policy and thermal-policy settings in place and monitors workload temperature at 78 °C core and 93 °C hotspot when available.

The Windows interface was developed with mocks. Treat the first run as integration validation. Driver support, full-load stability and performance on this physical card remain to be measured. [Windows validation runbook](docs/windows-validation.md)

## Import benchmark history

```text
python -m oc_optimize import-history C:/benchmarks/steel-nomad.csv
```

The CSV uses the header in [examples/benchmark-history-template.csv](examples/benchmark-history-template.csv). Use `historical-reported` for secondary records and `hardware-measured` for measurements you made on the hardware. Optional values can be left blank. Scores require a benchmark name and configuration. Imports are transactional and exact duplicates are skipped. Historical and hardware evidence are excluded from simulation training.

[Architecture and data formats](docs/architecture.md) · [NVOC source audit](docs/upstream-audit.md)
