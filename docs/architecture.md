# Architecture

[Documentation index](README.md)

The root launcher imports `av1an_helper_core.cli.main`. The runtime uses Python’s
standard library and invokes external media tools with argument lists.

| Module | Responsibility |
| --- | --- |
| `cli.py` | Command-specific public interface and request parsing |
| `test_scenes.py` | Source test clips, selection, timing verification and publication; shared by both launchers |
| `legacy.py` | Original argument grammar and compatibility mapping |
| `models.py` | Immutable requests, options, jobs, and results |
| `planning.py` | Read-only discovery, validation, and destination planning |
| `audio_selection.py` | Batch reference capture, title/language matching |
| `media.py` | Probing, track selection, remuxing, preflight, output verification |
| `encoders.py` | Encoder parameters and av1an command construction |
| `tools.py` | Tool discovery/capabilities and resource detection |
| `processes.py` | Captured/streamed subprocesses, deadlines, cancellation |
| `storage.py` | Workdirs, publication, path protection, atomic JSON |
| `retained.py` | Versioned manifests and saved-run validation |
| `hdr.py` | HDR detection, resolved color parameters, dynamic metadata staging and final verification |
| `preprocessing.py` | Conservative crop detection and expected cropped dimensions |
| `grain.py` | Native grain capability and signaling checks |
| `vmaf.py` | Comparison validation, decoded timelines, scoring, reports |
| `workflows.py` | Encode, analysis, reuse, and sequential batch execution |

The original source remains the reference for verification after audio-selection
remuxing. Encodes are staged in a unique workdir and published after checks pass.
Failures retain diagnostics. VMAF runs after verified media is published and
publishes complete reports with the summary last.

Keep this flow intact during structural changes. Public flags/defaults, source
identity validation, manifest formats, track preservation, and publication rules
are covered by the [test workflow](../CONTRIBUTING.md).

[Archived implementation plans](archive/README.md) describe earlier checkpoints;
they do not replace the current modules or user documentation.
