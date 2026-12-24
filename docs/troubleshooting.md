# Troubleshooting

Every message below comes from a supervised hardware command (CLI `hardware-*` or a GUI job). In
each case OC Optimize leaves the card at verified stock, or latches the emergency stop if it cannot
verify stock. A latched stop is cleared only by `hardware-recover`.

## "Administrator rights required"

Hardware writes go through NVAPI, and NVAPI refuses every clock write from a process that is not
elevated (`NVAPI_INVALID_USER_PRIVILEGE`, -137). That includes the watchdog's write back to stock.
OC Optimize therefore checks for administrator rights **before** it starts any workload or write.
Without them, nothing runs:

- CLI: `hardware-integration-test`, `hardware-trial`, `hardware-vf-scan`, `hardware-vram-scan`,
  `hardware-validate-profile` and `hardware-recover` stop with this message. Read-only commands
  (`doctor`, `hardware-check`, `hardware-stock-test`, `hardware-report`, `diagnostic-export`)
  work without elevation.
- GUI: the job is refused with a dialog before the confirmation step.

To fix it, start the terminal or the GUI with **Run as administrator**. OC Optimize never tries to
elevate itself. Installing or running the app read-only still needs no administrator rights.
Emulated jobs (`--simulate` in the GUI) never need elevation.

## "CUDA - Force P2 State"

The NVIDIA driver profile setting **CUDA - Force P2 State** caps CUDA programs at the P2
memory clock. While it is On, OC Optimize's memory workloads cannot reach P0, and P0 is where
memory offsets apply. The integration gate runs its VRAM reference first. If memory never
reaches P0, the gate stops at that point, before any write, with a message naming the setting.

To fix it, open NVIDIA Profile Inspector, go to the **Global** profile, set
*CUDA - Force P2 State* to **Off**, apply, and run the command again. You can set it back afterwards.
OC Optimize reads this behaviour; it never changes driver profiles or settings.

Evidence scope: measured on one RTX 3070 Founders Edition (GA104) with driver 617.42. With the
setting On, the CUDA and VRAM workloads ran in P2 or P3; with it Off they ran in P0. The
setting's default on other GeForce drivers and cards has not been verified here.

## Driver version

The integration gate's binding includes the driver version, the GPU, the native binary hashes,
the app version and the safety limits. After a driver update every experimental command refuses
to run until `hardware-integration-test` passes again on the new driver. The only driver measured
is 617.42 (see [hardware-compatibility.md](hardware-compatibility.md)). On any other version the
card is `read-only` unless you pass `--driver <version>` and the gate re-checks the V/F semantics.

## Thermal aborts (core or hotspot limit)

Defaults: 78 °C core and 93 °C hotspot. The watchdog checks them throughout every workload,
including stock references. Reaching either one ends the trial, restores stock and latches the
emergency stop. Run `hardware-recover --supervised`, then let the card cool before retrying.

- `--hotspot-c N` raises the hotspot stop up to 95 °C, the built-in maximum (`--core-c` goes up to
  80 °C). The gate's binding includes the limits. A gate passed with `--hotspot-c 95` covers
  only later commands that use the same value.
- The stressor runs at a higher hotspot-to-core gap than games do. On the reference RTX 3070 FE
  the gap was about 23 °C under the stressor and 13 to 15 °C in games. A stock reference can
  reach 93 °C hotspot in a warm room even when games never do.
- Prefer better airflow or a cooler room to a higher limit. A higher stop limit does not make
  the card any cooler.

### Hotspot stop at stock

On the reference RTX 3070 FE, the stress tool's **stock** Vulkan reference reaches 92–95 °C
hotspot with the fan on automatic, so the gate can stop before any write. The gate passed there
only with the GPU fan at 100 % (for example in MSI Afterburner). Clean dust filters, improve case
airflow, and let the card cool to idle before retrying. A card that needs a raised hotspot stop at
stock has little thermal headroom for tuning.

### PCIe slot power

OC Optimize never changes the power limit. For reference: the reference card drew up to about
6.0 A through the PCIe slot at its stock 220 W (the slot is specified for 5.5 A), and about 6.6 A
in a 240 W test outside OC Optimize. Raising the power limit in other tools increases that load.

## Emergency stop latched / trial left pending

The stop latches after a limit trip, a failed or unverified rollback, a lost controller (the
watchdog restored stock) or a second stop during a final rollback. A trial left pending means the
controller exited before it recorded a verified rollback. In both cases run, as administrator:

```powershell
oc-optimize hardware-recover --supervised --gpu <UUID> --db <the same journal>
```

The GUI's Diagnostics page shows both states and has a Recover button. While a job runs, the GUI
hides that job's own in-flight trial; a trial already pending before the job started stays shown.

## "The journal … cannot be read"

The journal file is damaged or is not an OC Optimize database. OC Optimize leaves it unchanged and
writes nothing to the GPU. Move the file aside (keep it for diagnosis) and run the command again
with a new `--db`. If a trial may have been interrupted, run `hardware-recover` first, on a new
journal if necessary; recovery writes only stock values. Include the damaged file in a bug report
only after you have checked it for personal data.

## "Locking 1081.25 mV exceeds the authorized 1081 mV"
A bug in 0.2.0-alpha.2 and earlier, fixed in the source after that release. The
scan's voltage ceiling was cut to a whole number, so a card whose stock peak is
fractional had its last voltage bin refused. The refusal comes before the lock
is written, and the card is returned to stock. Resuming stops at the same bin.

In an affected version, start a new scan with a whole-number ceiling below your
stock peak: on the Optimize page open **Advanced**, untick **Stock peak** next
to **Highest bin**, and enter a value such as 1050 mV. On the command line, use
`--max-mv 1050`.

## Inconclusive points in a V/F or VRAM scan

Each finished trial prints an outcome line, `-> passed`, `-> unstable: …` or `-> limit: …`,
followed by the reason. After each voltage bin, a summary line gives its coverage, any confirmed
offset and the offsets that were inconclusive. Inconclusive means that limit or telemetry
conditions prevented a verdict: power or thermal limit, clock stretching, or a point the driver
normalized away. It is never counted as a pass.
