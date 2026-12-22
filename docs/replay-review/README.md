# DEV1150 replay diagnostics through control 16

**Three raw right-camera channel changes explain all four preprocessed
differences from execute16.** Both fixed replays reproduced the same images
as the previous fixed replay. The strict archive gate stays closed.

Start with the [latest paired results](#pixel-attribution-through-control-16),
[shininess comparison](#previous-valid-shininess-on-nvidia) and
[renderer lifetime experiment](#earlier-controlled-nvidia-lifetime-replay).
The sections below follow the investigation in reverse chronological order.
The initial synthetic inventory and earlier decisions describe what was
known at each stage. Both renderer changes are opt-in diagnostics.

## Pixel attribution through control 16

The [pixel receipt](nvidia-pixel-sources.json) covers two fresh processes
with `render_trace="pixels"`. Both retain the construction simulator and
preserve previous valid shininess. The [worker](../../tools/dev1150_worker.py)
compares the archived and observed bytes, introduces each difference alone
on an archive copy, then reverses each one on a live copy. Both directions
gave the same output changes with the official 0.95 crop (243 × 243 starting
at 6, 6) and bilinear resize to 256 × 256 in Pillow 12.3.0.

Coordinates are zero-based (x, y) from the top left of the wrapper image.
Values run from execute16 to replay. All seven raw channel values fell by one.

| Control | Camera | Raw coordinate and channel | Raw bytes | Output coordinate and bytes |
| ---: | --- | --- | --- | --- |
| 0 | Left | (149, 86) G | 79 → 78 | No change |
| 2 | Right | (176, 40) R | 100 → 99 | (179, 36) 101 → 100 |
| 2 | Right | (126, 96) R | 112 → 111 | No change |
| 4 | Right | (34, 79) G | 49 → 48 | (29, 77) 49 → 48 and (30, 77) 56 → 55 |
| 5 | Right | (194, 129) G | 74 → 73 | No change |
| 7 | Left | (208, 114) B | 48 → 47 | No change |
| 16 | Right | (244, 117) R | 97 → 96 | (251, 117) 101 → 100 |

The receipt records each change as [x, y, RGB channel index, archive byte,
live byte]. The effects array follows the raw changes in order. Offline,
applying the recorded raw changes to archive copies reproduced all 51 live
hashes in each run. Restoring just the three contributing channels on
these copies produced 51/51 exact preprocessed images in each run, up from
48/51. No simulator input, archived frame or evaluator output was patched.
The frame 4 right and frame 7 left images also match execute8 exactly.

All 108 draws were clean and immediate second reads were byte-identical.
The delivered images matched vertically flipped framebuffer reads. Native
and converted state matched execute16 at all 17 observations per process.
Only the task component hashes differed between processes. The discrepancy
is present in live readback before cropping. The archived run lacks the
telemetry to attribute the raw differences to a particular rendering or
simulation operation.

Recompute with `python tools/summarize_dev1150.py docs/replay-review/nvidia-pixel-sources.json`.
One Runpod L40S (driver 595.112.07, EGL 1.5, AMD EPYC 9354) ran both
processes. No policy ran. Independent checks confirmed Runpod deletion and
Modal shutdown. Estimated compute and transfer were USD 0.75 before disk
and overhead. Modal reported USD 0.603, overlapping the CPU and transfer
estimate. Final Runpod billing was unavailable. The cap was USD 2.

## Previous valid shininess on NVIDIA

The [paired replay](nvidia-previous-shininess.json) ran the same 16 frozen
controls in fresh processes on one NVIDIA L40S, driver 595.112.07, EGL 1.5,
MuJoCo 3.3.1. Both retained the construction simulator. The only intended
treatment was the opt-in `render_trace="previous"` mode in process 2.

| Measurement | Unchanged baseline | Previous valid value |
| --- | ---: | ---: |
| Draws with GL_INVALID_VALUE | 54/54 | 0/54 |
| NVIDIA shininess messages | 3,294 | 0 |
| Raw images exact against execute16 | 45/51 | 45/51 |
| Preprocessed images exact against execute16 | 48/51 | 48/51 |
| Native and converted state exact | 17/17 | 17/17 |

All 54 direct RGB hashes agreed between processes, including three extra
reset reads. All 51 wrapper images agreed between processes and matched
the vertically flipped readbacks. Every treatment draw substituted 61
values. Across draws the previous values were approximately 0.447214
(2,808 times), 0.1 (324 times) and 0.25 (162 times). Only task hashes
differed between the two processes.

Against execute16, seven raw channel values differed by one at steps
0, 2, 4, 5, 7 and 16. Four one-level differences remained after crop and
resize, all in the right camera at steps 2, 4 and 16. These differences
also matched the earlier retained lifetime run. The separate rotation
discrepancy in the clamping experiment did not recur.

The [diagnostic](../../tools/render_error_audit.py) reads the front
material shininess at draw entry and follows the pinned renderer's regular
reflective and opaque geometry order. For each invalid opaque shininess it
temporarily assigns the last valid value, restoring the scene afterward.
This experiment does not establish correctness for transparent materials,
other render passes, drivers or episodes. Default replay behavior is
unchanged. The [local controls](previous-shininess-controls.json) compare
a rejected update, zero clamping and a previous value of 0.75.

```sh
python tools/probe_render_error.py /path/to/robosuite/robosuite --previous
python tools/summarize_dev1150.py docs/replay-review/nvidia-previous-shininess.json
```

Runpod rejected the first allocation with HTTP 400 and no pod was created.
A second packaging attempt led to one GPU allocation. Both Modal apps
were confirmed stopped and the Runpod pod confirmed absent. Combined
estimated compute and payload transfer were USD 0.81 before disk and
overhead under the USD 2 cap. Final billing was unavailable. No policy ran.

## NVIDIA render error isolation

The [controlled replay](nvidia-render-error.json) used two fresh processes
on one L40S with driver 595.112.07, EGL 1.5 and MuJoCo 3.3.1. Both retained
the construction simulator and replayed the same 16 archive controls.
The baseline left the scene unchanged. The second process temporarily
bounded out-of-range scene parameters only during each draw.

| Measurement | Baseline | Temporary limits |
| --- | ---: | ---: |
| Draws raising GL_INVALID_VALUE | 54/54 | 0/54 |
| NVIDIA shininess messages | 3,294 | 0 |
| Complete framebuffer and successful read | 54/54 | 54/54 |
| Wrapper images matching vertically flipped readback | 51/51 | 51/51 |
| Raw RGB channel values differing from execute16 | 170 | 92,854 |
| Preprocessed channel values differing from execute16 | 210 | 110,038 |
| Native state observations matching execute16 | 13/17 | 13/17 |

Each baseline draw reported 61 shininess messages. The error queue was
clear immediately before mjr_render and showed 0x0501 immediately after.
The first recorded example was scene geom 83, material 83, object 121,
with shininess −1.0. [MuJoCo 3.3.1](https://github.com/google-deepmind/mujoco/blob/3.3.1/src/render/render_gl3.c#L264)
multiplies that by 128 for glMaterialf, giving −128 outside the allowed
0 through 128 range. The treatment used zero for this example. Only the
first example per field was retained. The trace cannot identify all 61
source materials or establish where their values originated.

The renderer trace drains the error queue before the separate readback
check. Use the render summary for end-to-end status. The inner readback
summary checks direct byte order only. All three delivered cameras per
observation matched after vertical reversal, including reset, which has
three additional reads. No camera hash was reused across names.

Both processes agreed on physics, model, controller and RNG hashes at
all 17 observations. Against the archive, both had identical differences
only in relative end-effector rotation at observations 0, 12, 14 and 16.
The largest angular difference was 0.000007573 degrees (rounded up). The
earlier retained run had exact state. The reason for the between-run
change remains unknown. Compare the two arms within this allocation
when assessing the effect of the scene limits.

Keep the temporary limits diagnostic only. To preserve historical images,
investigate which material state OpenGL retains when it rejects the
invalid update. Check that separately from rotation reproducibility.

Recompute with `python tools/summarize_dev1150.py docs/replay-review/nvidia-render-error.json`.
Independent checks confirmed Runpod deletion and Modal shutdown. Compute
and payload transfer were estimated at USD 0.74 before disk and overhead.
The launch bound was USD 1.59 under the USD 2 cap. Final billing was
unavailable. No policy ran.

## Offline controls before NVIDIA instrumentation

The previous retained NVIDIA arm recorded GL_INVALID_VALUE before 54/54 readbacks,
also seen on all 18 complete-framebuffer reads in the control arm. The
probe and read themselves reported zero errors on those calls. That earlier trace did not bracket the preceding draw.

The [offline controls](render-error-controls.json) show why the error
number alone is insufficient. On llvmpipe with MuJoCo 3.3.1 and the pinned
RoboSuite bindings, each synthetic case rendered three camera views.

| Scene input | Driver report during mjr_render | Errors after limiting the value | Views with changed bytes |
| --- | --- | ---: | ---: |
| Default scene | None | 0/3 | 0/3 |
| Shininess 1.5 | glMaterial, 192 outside 0–128 | 0/3 | 3/3 |
| Spotlight cutoff 120° | glLight | 0/3 | 3/3 |

All 18 readbacks succeeded. Both injected errors appeared only between
entry and exit of mjr_render, on all three cameras. Two complete runs
produced identical evidence. The [MuJoCo renderer](https://github.com/google-deepmind/mujoco/blob/3.3.1/src/render/render_gl3.c#L264)
multiplies shininess by 128 and passes spot parameters to glLightf.
Neither injected value has been observed in the actual episode. Limiting
values can change pixels and is only a diagnostic intervention.

Run `python tools/probe_render_error.py /path/to/robosuite/robosuite` in
the local EGL environment described below. The opt-in worker flag
`render_trace` retains the constructor simulator in both processes.
The [trace](../../tools/render_error_audit.py) drains errors around scene
update, draw and readback, collects driver messages, and compares direct
and vertically flipped hashes against wrapper images. Use the per-sample
`clean` flag for the complete path. The inner readback check only covers
the framebuffer and read after earlier errors have been recorded. The
second arm temporarily limits out-of-range scene inputs during drawing
and restores them even if the draw fails. No default replay behavior changes.

## Earlier controlled NVIDIA lifetime replay

The [receipt](nvidia-context-lifetime.json) records two fresh processes on
one Runpod L40S, driver 595.112.07, EGL 1.5 and MuJoCo 3.3.1. Both replayed
the same verified 16 controls with natural garbage collection and the
[same instrumentation](../../tools/readback_audit.py). The second held a
strong reference to the construction simulator until after replay. No
policy ran. The initial reset generated six read calls, then each control
generated three, yielding 54 calls for 51 delivered camera images per arm.

| Observation | Natural lifetime | Retained simulator |
| --- | --- | --- |
| Old renderer cleanup | After frame 4 reads, non-owner context | After frame 16, owner context |
| Complete framebuffer, changed buffer, no read error | 18/54 | 54/54 |
| Marker untouched | 36/54 | 0/54 |
| Native and converted state exact | 17/17 | 17/17 |
| Raw RGB exact across all cameras | 2/17 | 11/17 |
| Preprocessed RGB exact across all cameras | 3/17 | 14/17 |

Both arms delivered identical arrays through frame 4. Starting at frame 5
in the control, framebuffer 1 was absent, the read binding was 0 and status
was 0x8219 (undefined). GL reported 0x0506 before readback and 0x0502 after.
All 36 failed wrapper images had the SHA-256 of the injected test marker.
Their repeated hash and large pixel differences measure the marker. This
supports the cleanup mechanism for the previous corruption, although the
previous runs did not trace cleanup. Physics, controller, model and RNG
hashes agreed between arms throughout. Task hashes differed from reset.

A separate GL_INVALID_VALUE (0x0501) was already pending before every
read with a complete framebuffer in both arms. Probe and read errors
were zero on those calls. The strict audit consequently rejected all
direct read hashes in both arms. The archive comparisons use the delivered
wrapper arrays. The subsequent render trace above locates the error and verifies the
read-to-wrapper transformation.

In the retained arm, seven raw channel values differed by one level across
frames 0, 2, 4, 5, 7 and 16. After crop and resize the right camera alone
differed at 2, 4 and 16 by one, two and one channel values respectively,
each off by one level. Both the frame 4 and frame 16 histories still differ.
No camera hash crossed names in the retained arm.

Recompute with `python tools/summarize_dev1150.py docs/replay-review/nvidia-context-lifetime.json`.
Independent checks confirmed Runpod deletion and Modal shutdown. Estimated
compute and transfer totaled USD 0.68 before disk and overhead. The launch
bound was USD 1.59 under the USD 2 cap. Final billing was unavailable.

## Offline investigation of cross-camera repeats

**Cleaning up an old simulator while the new context was current deleted
the new framebuffer on llvmpipe.** Switching to the old context for the
same cleanup prevented the failure. This gives us a specific mechanism to
test on NVIDIA. The recorded runs lack context and readback telemetry.

The pinned [RoboCasa wrapper](https://github.com/robocasa/robocasa/blob/456174f62b89b8fca99eaaf33949c29fec9cfc2a/robocasa/wrappers/gym_wrapper.py#L168-L178)
resets during construction and again for the seeded episode. The
[hard reset](https://github.com/ARISE-Initiative/robosuite/blob/5ce6643f3092639d08f7b0f90ed1c6a84f50552c/robosuite/environments/base.py#L280-L303)
can replace the simulator without freeing it on the mjviewer path.
The [rendering code](https://github.com/ARISE-Initiative/robosuite/blob/5ce6643f3092639d08f7b0f90ed1c6a84f50552c/robosuite/utils/binding_utils.py#L78-L208)
creates a reference cycle between simulator and renderer. Cleanup calls
`con.free()` without first binding the owning context. Both contexts
assigned framebuffer ID 1 in this experiment.

The [probe](../../tools/probe_context_lifetime.py) uses a static synthetic
scene, three cameras and 17 observations per fresh process. It forces
collection at the two previously observed failure points. These timings
were inputs. Each cell counts failed reads out of 51.

| Old simulator handling | Frame 5 trigger | Frame 11 trigger |
| --- | ---: | ---: |
| Collect with new context current | 36 | 18 |
| Collect with old context current | 0 | 0 |
| Free before creating new simulator | 0 | 0 |
| Retain through final read | 0 | 0 |

In the two failing trials, the active framebuffer disappeared across
collection. Every subsequent read left all 196,608 marker bytes untouched
and the trials reported GL_INVALID_FRAMEBUFFER_OPERATION (0x0506).
Production reads into `np.empty`, so a failed read could expose pixels
left by a previous camera. Copying the image downstream would preserve
those bytes. The marker deliberately prevents observing recycled memory.
This experiment neither reproduces the precise hash sequence nor explains
the earlier one-level pixel differences.

Reproduce with Python 3.12.14, MuJoCo 3.3.1, NumPy 2.5.5, PyOpenGL 3.1.10
and Mesa EGL llvmpipe. Use the RoboSuite revision linked above. The probe
checks the two source hashes and isolates those modules with GPU rendering
enabled in a minimal macros file.

```sh
python tools/probe_context_lifetime.py /path/to/robosuite/robosuite
```

Two complete runs produced identical [results](context-lifetime.json).
For the next NVIDIA comparison, trace old renderer finalization and retain
the construction simulator through observation 16 in the treatment arm.
Bind its own context for cleanup. In both arms check framebuffer existence
and completeness, GL errors and marker overwrite before accepting any
image hash. Evaluate the earlier pixel differences separately.

## Earlier NVIDIA execute16 diagnostic

The [receipt](nvidia-execute16.json) retains both per-step traces, control
hashes, archive references and independent cleanup checks. Reproduce the
summary with the [offline analyzer](../../tools/summarize_dev1150.py).

```sh
python tools/summarize_dev1150.py docs/replay-review/nvidia-execute16.json
```

Both processes ran on one Runpod L40S (NVIDIA EGL 1.5, driver 595.112.07,
MuJoCo 3.3.1). The [worker](../../tools/dev1150_worker.py) verified all
51 reference images and the 16 × 12 float32 control queue. The diagnostic
continued after recording the strict failure at reset. It never fed
archived images into the simulator. No policy ran.

| Against execute16 | Process 1 | Process 2 |
|---|---:|---:|
| Native and converted state matches | 17/17 | 17/17 |
| Raw RGB matches, all cameras | 2/17 | 6/17 |
| Cropped RGB matches, all cameras | 3/17 | 9/17 |
| First widespread RGB difference | 5 | 11 |
| Distinct hashes repeated across camera names | 9 | 3 |

Flags, instructions and 50 ms timestamps matched throughout. Both resets
had a single one-level raw difference that disappeared after the evaluator's
0.95 crop and resize. At frame 2 two right-camera channels differed by one
level, leaving one changed channel after preprocessing. At frame 4 one
right-camera channel differed by one level, leaving two after preprocessing.
Thus the frame-4 history [0, 0, 2, 4] differed in both runs. The frame-16
history [10, 12, 14, 16] also differed.

In both processes a single image hash occurred at left 14, right 15 and
wrist 16. The repeated hash was different between processes. None of the
51 archived frames shared a hash across camera names. Investigate image
acquisition and buffer lifetime by fingerprinting each camera immediately
after render, after readback and after wrapper collection. The hashes alone
do not establish a cause.

Between processes, physics, model, controller and RNG hashes agreed at
every step. Task hashes differed throughout, with 34 changed leaves through
frame 4. History, observation and observable hashes first diverged at 5.
The archive lacks per-step hidden state hashes, so this is repeatability
between fresh runs only. The final coverage logs list 1,850 omitted task
entries, 13 controller entries and 92 observable entries per process.

A first CPU upload failed before GPU launch. The streamed upload passed
checksum verification. Estimated cost across both attempts was USD 0.88
for compute and payload transfer before disk and overhead. Provider billing
was incomplete. Independent checks confirmed both Modal Apps stopped and
the Runpod pod absent. The cap was USD 2.

## Earlier reset comparison

**Runpod comparison verified at reset. Exact raw replay remains closed.**
The NVIDIA L40S matched execute16 after the official crop and resize.
Only one raw green value differed. No actions or policy calls ran.

## Runpod simulator comparison

The [receipt](runpod-renderers.json) records the same DEV1150 reset in two
fresh processes on one L40S. Both passed the pinned simulator gate, including
source revisions, dependency pins and 123,236 asset inventory checks.
Both matched all five execute16 native state arrays with zero quaternion
error. Substituting archive RGB alone restored the execute16 fingerprint
in each process. Physics, model, controller, global/environment RNG,
flattened state and all five selected model arrays matched between arms.
History, observation, observables and task hashes differed. These checks
do not establish equality of every latent field.

| Compared with execute16 | Raw pixels changed / 196,608 | Largest channel difference | Pixels changed after crop |
|---|---:|---:|---:|
| llvmpipe, OSMesa, Mesa 22.3.6 | 152,258 | 89 | 155,190 |
| NVIDIA L40S, EGL 1.5, driver 595.112.07 | 1 | 1 | 0 |

The software arm reproduced the earlier Modal raw camera hashes. The GPU
right and wrist images matched execute16 exactly. The left image hash matched
the retained four-control acceptance recording (mechanism-952f11829e024222).
Rechecking that raw image against execute16 located the sole difference at
zero-based (x=149, y=86), green 78 on NVIDIA versus 79 in execute16.
The official 0.95 crop and bilinear resize with Pillow 12.3.0 removed it.
This supports a rendering explanation for the broad reset discrepancy.
The software and hardware arms also used different context APIs. The
original renderer remains unknown. The result covers neither control 16 nor
subsequent policy behavior.

The first CPU packaging attempt ended at a log stream timeout. The first
Runpod trial reached reset but Mesa EGL initialization failed. A later
capacity check stopped before GPU allocation. The completed trial selected
the pinned RoboSuite OSMesa path for llvmpipe and EGL for NVIDIA. Both
transferred simulator bundles passed SHA-256 checks. No model weights were
transferred. Both pods were deleted and all four Modal Apps were confirmed
stopped. Estimated compute and transfer total about USD 1.59 across attempts
using quoted rates and elapsed time, before disk and network overhead.
The budget was USD 2 and provider billing was incomplete at last check.

## Earlier standalone probe

A standalone
[probe](../../tools/probe_nvidia_egl.py) passed on a temporary Secure Cloud
L40S pod. The previous Modal comparison produced only a software reset.
The two results cover different runtimes.

## Standalone NVIDIA context

The [receipt](nvidia-egl.json) records NVIDIA EGL 1.5, OpenGL 4.6.0,
renderer `NVIDIA L40S/PCIe/SSE2` and driver 595.112.07. The probe selected
the NVIDIA EGL vendor library, created a device-backed OpenGL context and
a 4 × 4 pbuffer, cleared it to magenta and read back all 16 RGB triples
exactly. A separate local Mesa control exercised the same readback with
the vendor checks adapted for software. The unmodified probe rejected
the local environment, which lacked the NVIDIA vendor library.

To repeat inside an allocated graphics-enabled runtime, expose
`NVIDIA_DRIVER_CAPABILITIES=compute,utility,graphics` at creation, install
the EGL and GL dispatch libraries (Debian packages libegl1 and libgl1)
and run `python tools/probe_nvidia_egl.py`. The host runtime must expose
the NVIDIA driver libraries. The receipt pins the Python base image.
The dispatch package versions were not separately pinned.

The one pod had a ten-minute stop time, no persistent mounts or exposed
ports and no restarts. Creation through confirmed termination took about
17 seconds at USD 1.09/hour, roughly USD 0.0051 in estimated compute.
The initial provider billing lookup returned no line item.

No simulator, model or episode data went to the pod. Repeat this check
inside the pinned simulator runtime before comparing the active contexts
and matching the physics and model inputs in both arms. The original
execute16 renderer remains unknown.

## Controlled renderer attempt

One cached L40S sandbox requested NVIDIA compute, utility and graphics
capabilities. Both processes used seed 1150, constructor seed 1000 and
Python hash seed 1. Each selected a single EGL vendor. Mesa reported
llvmpipe (LLVM 15.0.7, 256 bits). The library loader could not open
`libEGL_nvidia.so.0`, and the checked driver directories yielded no matching
files. With only NVIDIA selected, RoboSuite raised ImportError in
`egl_context.py` during reset. The second process produced no observation.
Neither identical state across backends nor a hardware image was established.

The Mesa reset matched the [third run](live-cameras.json) on the differing
native quaternion and three camera hashes, composite fingerprint and all
audited components except task. It measured **0.0000034862°** relative
end-effector rotation error against execute16, with zero base rotation
error. The maximum quaternion component difference was 2.98e-8.

Compared with the [fourth run](live-angular.json), both reported the same
renderer and driver versions. All five selected model arrays matched
individually, while the 228-value flattened physics hash differed.
Substituting all eight archived observation arrays still failed to restore
the composite. The fourth run restored it with those same selected model
arrays. This isolates a difference in the flattened physics input to the
composite. The wider model audit also changed outside those five arrays.
The magnitude and source of the physics change are unknown.

Before another simulator comparison, require a successful NVIDIA-only EGL
context probe reporting the hardware renderer in the intended runtime.
The [worker](../../tools/dev1150_worker.py) checks both active contexts,
native state, physics, model, controller and RNG agreement and compares raw
and cropped images when both frames exist.

One USD 1.83095 reservation under the USD 2 cap. Independent cleanup
confirmed zero active containers and sandboxes and a stopped App. No retry.

## Live angle, physics and renderer diagnostic

The [fourth receipt](live-angular.json) records two fresh processes on one
worker. Both matched all five native arrays and the converted policy state.
Shortest angular distance after quaternion normalization and sign alignment
was zero radians for both the base and relative end effector. The largest
absolute quaternion component difference was also zero.

Both the RGB-only substitution and the all-array substitution reproduced
the execute16 reset fingerprint with live simulator state. This supports
exact agreement of the 228 flattened physics values and the five model
arrays covered by that fingerprint (geometry colors, camera positions and
quaternions, light positions and directions). The two fresh processes
also matched on their separate hashes for each of those inputs and the
broader physics and model components. The archive lacks separate hashes
for comparison with the broader components or later controls.

The active OpenGL context reported **Mesa llvmpipe (LLVM 15.0.7, 256 bits)**,
a CPU software renderer. The worker had an NVIDIA L40S with driver 620.70.10.
Other versions were MuJoCo 3.3.1, Mesa Project EGL 1.5 and OpenGL 4.5
Compatibility Profile, Mesa 23.2.1-1ubuntu3.1~22.04.4. Raw changes covered
152,258 of 196,608 pixels (77.44%). The archive lacks an active renderer
record. A renderer difference is a plausible cause to test, not established
by this measurement.

These resets matched the first four fresh resets on all three camera hashes,
the live composite and every audited component except task. The third run
below remains distinct. Its rotation mismatch did not recur, and that
receipt retained only a hash of the differing quaternion. Its angular
magnitude remains unknown. The next controlled comparison would vary the
verified active renderer while holding the measured physics and model
inputs fixed. Preserve the original byte comparisons.

One approved run reserved USD 1.83095 under a USD 2 cap. Independent
cleanup confirmed the App stopped with zero active containers and sandboxes.
The billing query returned no line item. No retry was launched.

## Live camera diagnostic

Two new processes on a single L40S produced identical pixel statistics
against execute16. Each camera has 65,536 pixels. A changed pixel has at
least one differing channel. Maximum differences are in 8-bit channel levels.

| View | Changed raw pixels | Max raw | Changed after crop | Max after crop |
|---|---:|---:|---:|---:|
| Left | 54,331 | 89 | 55,016 | 65 |
| Right | 54,683 | 67 | 55,242 | 57 |
| Wrist | 43,244 | 76 | 44,932 | 57 |

Across the three views, 77.44% of raw pixels changed. Of 431,960 changed
channels, 419,199 increased (97.05%). Mean absolute difference over all
channels was 1.53 levels. After the official 0.95 crop and resize on Pillow
12.3.0, 78.93% of pixels differed. The left and right image hashes match
all four earlier live resets, so their raw differences also apply there.
The wrist hash changed between runs.

Both new resets differed from execute16 in the relative end-effector
quaternion. The other four native arrays matched. The receipt stores only
a hash for that four-float vector. Its angular difference is unknown.
With archived RGB substituted in a copy, the reset digest still differed
in both processes. The [digest](../../coppertop/performance_runtime.py)
covers converted state, flattened simulation state and selected model arrays.
It cannot distinguish their contributions. Across the three runs, physics,
model, controller, observables, history and observation each had two distinct
hashes. The RNG component had one and task had six. Within each pair only
task varied. No comparison here establishes a renderer or hardware cause.

Both processes confirmed layout 56, style 43 and 17 distinct generators
separate from the environment generator among 23 Box objects. The task
comparison again found 36 changes across 18 owners and the same two mug
string paths. This supports the offline reconstruction without identifying
all masked owners.

This run prompted a follow-up measuring angular distance between sign-equivalent
quaternions and a second diagnostic fingerprint with all archived observation
arrays substituted while retaining fresh simulator and model state. Record
the host CPU, GPU driver and EGL renderer alongside those results to compare
workers. The original verdict must still use the untouched observation.

One approved run reserved USD 1.83095 under a USD 2 cap. Independent cleanup
confirmed the App stopped with zero active containers and sandboxes. The
billing report had no line item at last check. No retry is authorized.

## First live reset

Two fresh RoboCasa processes on one L40S worker
failed the exact execute16 check at reset, before action 0. Neither reached
the frame-4 decision or the 12-control continuation. The worker made zero
policy calls. See the [live receipt](live-reset.json) and [current worker](../../tools/dev1150_worker.py). The receipt pins the earlier
worker digest. The field diagnostics below were added after that run.

| Comparison at observation 0 | Result |
|---|---|
| Both fresh processes against execute16 | All five native state arrays and instruction matched. All three raw camera hashes and the composite reset fingerprint differed. |
| Fresh process 1 against fresh process 2 | Identical composite fingerprint, cameras, physics, model, controller, RNG, observables, history and observation hashes. The task hash differed. |

The task audit omitted 1,850 entries in each process, controller 12 and
observables 92. A mismatch in the audited task fields does not identify the
field or establish a behavioral difference. The original run lacks individual
physics and task hashes. The worker returned camera hashes only, so the size
and cause of the image differences remain unknown. The single-channel
changes below belong to a different comparison.

The cached image passed both simulator gates. One sandbox ran two isolated
processes. A separate lookup confirmed the App stopped and zero active
containers and sandboxes. The USD 1.83095 reservation was under the approved
USD 2 cap. The initial App billing query returned no line item. Approval was
consumed. No retry is scheduled.

## Field-level rerun

The [second live receipt](live-fields.json) records a separately authorized
USD 2 run, with the same input packet, image, L40S and two-process stop rule.
Both processes stopped at observation 0. Across all four fresh resets the
same seven component hashes matched, and all four task hashes were distinct.
The three cameras matched each other across processes but differed from the
archive. No actions ran. The diagnostic cannot establish a causal link
between the image and task discrepancies.

The two new processes differed in 36 projected values across 18 owners.
No paths were added or removed, the set of omitted paths was unchanged,
and the values differed even when compared without regard to ordering.
The bounded report identifies two strings under `env_fields.object_cfgs`
and seven distinct fixtures with two changed RNG fields each. The other
ten owners are unnamed. The samples show integers for the first three
fixture generators. The separate RNG component covers Python, NumPy's
global state and the environment generator. Fixture generators live in
the task projection.

### Possible source of fixture randomness

In the pinned RoboCasa revision, [FixtureStack](https://github.com/robocasa/robocasa/blob/456174f62b89b8fca99eaaf33949c29fec9cfc2a/robocasa/models/fixtures/fixture_stack.py#L133-L135)
sets the base configuration's RNG but calls the initializer without its
`rng` argument. [initialize_fixture](https://github.com/robocasa/robocasa/blob/456174f62b89b8fca99eaaf33949c29fec9cfc2a/robocasa/models/scenes/scene_utils.py#L33-L76)
replaces the configured value with the default `None`. The [Box constructor](https://github.com/robocasa/robocasa/blob/456174f62b89b8fca99eaaf33949c29fec9cfc2a/robocasa/models/fixtures/others.py#L73-L76)
then calls `np.random.default_rng()` without a seed. A local simulation of
this argument flow produced two differing integer fields per generator.
Explicitly forwarding a fresh identically seeded generator in each trial
gave zero differences. This was a source-level reproduction only. The
masked owners cannot confirm the fixture classes, whether those generators
are used during motion, or what changed in the two strings.

The USD 1.83095 reservation was within the new cap. Billing returned no
line item at last check. Independent cleanup confirmed zero active
containers and sandboxes. No retry is authorized by this receipt.

### Offline reconstruction of the field differences

The [probe](../../tools/probe_dev1150.py) uses the same projection and
field comparison as the live diagnostic. It checks two Git blob IDs and
reads literals and YAML without loading the simulator. Run it with Python,
NumPy and PyYAML against the package directory at the pinned RoboCasa revision.

```sh
python tools/probe_dev1150.py /path/to/robocasa/robocasa
```

| Change introduced in the probe | Changed values | Owners | Same values ignoring order |
|---|---:|---:|---|
| Swap mug group labels | 2 | 1 | Yes |
| Replace stack-base generators | 34 | 17 | No |
| Both | 36 | 18 | No |
| Live process comparison | 36 | 18 | No |

No paths or omission entries appeared or disappeared. The live report sorts
owners by count. Its largest count is two, so all 18 owners contributed two
changes each. Ten owners remain unidentified.

**Mug labels.** RoboCasa builds [group keys from a set](https://github.com/robocasa/robocasa/blob/456174f62b89b8fca99eaaf33949c29fec9cfc2a/robocasa/models/objects/kitchen_objects.py#L2955-L2972)
and [records matching keys in iteration order](https://github.com/robocasa/robocasa/blob/456174f62b89b8fca99eaaf33949c29fec9cfc2a/robocasa/models/objects/kitchen_object_utils.py#L488-L499).
Eight local Python 3.12 processes with hash seeds 1–8 split evenly between
`all, mug, receptacle, stackable` and `all, mug, stackable, receptacle`.
Positions 2 and 3 of `object_cfgs[0].info.groups_containing_sampled_obj`
matched both live string path IDs (`af5f57d664f4b381`, `8d32682b04087b88`).
The receipt omits values, so the swap remains inferred. The [setup checks](https://github.com/robocasa/robocasa/blob/456174f62b89b8fca99eaaf33949c29fec9cfc2a/robocasa/environments/kitchen/kitchen.py#L865-L920)
use membership, which survives that swap.

**Stack count.** The first [pretrain](https://github.com/robocasa/robocasa/blob/456174f62b89b8fca99eaaf33949c29fec9cfc2a/robocasa/utils/env_utils.py#L91-L95)
[layout and style draw](https://github.com/robocasa/robocasa/blob/456174f62b89b8fca99eaaf33949c29fec9cfc2a/robocasa/environments/kitchen/kitchen.py#L590-L596) for
seed 1150 predicts [layout 56](https://github.com/robocasa/robocasa/blob/456174f62b89b8fca99eaaf33949c29fec9cfc2a/robocasa/models/assets/scenes/kitchen_layouts/train/layout056.yaml)
and style 43. The layout has 17 enabled stacks. Each gets a base by default.
Replacing 17 unseeded generators changes two integers per generator.
This prediction assumes no layout retry or metadata override. The receipt
does not identify the selected layout or the masked fixture classes.

**Action loop.** [Kitchen](https://github.com/robocasa/robocasa/blob/456174f62b89b8fca99eaaf33949c29fec9cfc2a/robocasa/environments/kitchen/kitchen.py#L1476-L1503)
calls fixture updates. [Box](https://github.com/robocasa/robocasa/blob/456174f62b89b8fca99eaaf33949c29fec9cfc2a/robocasa/models/fixtures/others.py#L16-L89)
only assigns its generator and its update is empty. No direct RNG reads
appeared in its pinned robosuite ancestry from [BoxObject](https://github.com/ARISE-Initiative/robosuite/blob/5ce6643f3092639d08f7b0f90ed1c6a84f50552c/robosuite/models/objects/primitive/box.py)
through MujocoModel. The [coffee success check](https://github.com/robocasa/robocasa/blob/456174f62b89b8fca99eaaf33949c29fec9cfc2a/robocasa/environments/kitchen/atomic/kitchen_coffee.py#L92-L106)
tests gripper distance and mug placement. Neither candidate has a use in
these inspected paths. Static inspection cannot rule out indirect reads
or establish behavior through control 16.

Keep the exact gate. The four fresh processes produced identical cameras
despite distinct task hashes. The next useful measurement is a per-camera
pixel comparison of fresh versus archived reset images, including changed
channel counts and maximum absolute differences. The live receipts contain
only hashes. No paid retry was launched for this analysis.

### Offline camera checks and next measurement

The [view check](../../tools/check_reset_views.py) reverified both local
archives and compared each candidate with all three fresh reset camera
hashes shared by the four processes. There were **zero exact matches**
among 1,728 candidates. The count includes repeated images across runs.
It covers observations 0–8, all three cameras, raw and 0.95 center-cropped
views (Pillow 13.0.0), all eight square orientations, and RGB or BGR order.
This rules out those transformations alone on the tested images. A one-level
difference would also prevent a match. Run with the local archive directory.

```sh
python tools/check_reset_views.py .local
```

The [worker](../../tools/dev1150_worker.py) now accepts an optional
`reset_rgb` mapping of camera keys to base64-encoded zlib-compressed raw RGB.
It verifies the bytes against each expected reset fingerprint, then measures
changed pixel and channel counts, maximum and total absolute differences,
increases and differences above one level before and after the official crop.
The local control comparison of execute16 with execute8 correctly reproduced
zero changes at reset and the known single-channel differences at 4 and 7.
The two-process dry run used a simulator double.

A separate diagnostic, `reset_with_archive_rgb`, substitutes verified camera
arrays in a shallow copy for one [fingerprint](../../coppertop/performance_runtime.py)
calculation. A match to execute16 would account for the composite mismatch
using RGB alone. It would also support equality of the flattened physics
state and selected geometry, camera and light arrays included in that
fingerprint. A mismatch would require investigating the other inputs and
fingerprint implementation. Neither outcome certifies the full simulator
state. The substitution never enters history, actions or the exact verdict.
The worker also reports the actual layout, style and number of distinct
Box generators separate from the environment generator.

## Offline investigation after the first reset failure

The task hash covers the environment's instance attributes and each fixture's
attributes. It includes caches and metadata alongside task variables. The
receipt cannot distinguish these sources. Tests of the [projection](../../coppertop/mechanism_robocasa.py)
and [field comparison](../../coppertop/task_trace.py) established the following.

- Changing dictionary insertion order or swapping opaque instances of the same
  class left the tested hashes unchanged. The serializer sorts string keys
  and substitutes null for opaque objects.
- Changing a scalar from positive to negative zero changed the hash. This
  shows why a mismatch alone cannot establish changed behavior.
- Moving an omitted value between two fields that both project to null
  preserved the hash and omission count but changed the omission paths.
  Two adjacent NumPy integers above the exact float64 integer range can also
  collapse to one value under the legacy conversion. These examples concern
  differences the gate could miss. They do not explain a failed comparison.

The replay worker now indexes the existing projection after computing the
strict hash. The second process compares those indexes in local scratch.
It reports changed, added and removed fields, scalar signed-zero differences,
and changes in omitted paths, with at most eight sample owners and path IDs.
No raw field values enter the report. An offline two-process test localized
an injected change to a fixture's `_turned_on` attribute. This is a test
case only. The live culprit remains unknown.

## Observed evidence from R2

Both [archives](../../manifests/clef-recovery/dev-archive-identities.json)
passed whole-file, manifest and member SHA-256 verification. The execute16
prefix contains the archive and receipt only. The archive has no per-step
simulator audit. Its reset fingerprint cannot establish latent state later.

The [comparison](observed.json) uses original RGB arrays, before video
compression or model preprocessing. The initial 16-action proposal was
identical. Both runs executed actions 0–7 identically. All five native state
arrays match byte for byte at observations 0–8. Two of 5,308,416 RGB channel
values differ, with zero-based coordinates.

| Frame | Camera | Pixel (x, y) | Channel | Execute16 | Execute8 |
|---|---|---|---|---:|---:|
| 4 | Right | (34, 79) | Green | 49 | 48 |
| 7 | Left | (208, 114) | Blue | 48 | 47 |

The first difference enters history [0, 0, 2, 4] at 200 ms and changes the
input hash. Action 8 differs, so stop the matched comparison at observation 8.
Neither renderer causation nor a policy effect follows from this discrepancy.
The original strict gate fails for this pair. Preserve the threshold.

The [crop check](crop.json) applied the evaluator's 0.95 center crop and
bilinear resize to all 27 raw images per recording through observation 8.
Frame 4 retained two one-level green differences at (29, 77) and (30, 77)
in the right view. The frame 7 discrepancy disappeared. Pillow 12.2.0 and
13.0.0 agreed with each other and with the crop function isolated from the
pinned evaluator source. The simulator lock specifies Pillow 12.3.0, which
was unavailable locally. No processor, tokenizer or model ran. This check
does not measure camera differences in the new live resets.

The earlier four-control acceptance (mechanism-952f11829e024222) also
differed from execute16 by one RGB level in one left-camera channel at reset.
Its wrapper hashes differ. A separate historical feasibility receipt
(mechanism-7bbd72b690f8641c) records a ValueError after four logged queries
without naming the failing check. Do not attribute that failure to rendering.

## Pre-run inventory and approved design (historical)

The local simulator gate failed at checkout_robocasa. The pinned source,
asset cache and GPU renderer are absent. The original Modal image
`im-uMab88d0cwA6MALkcTf5VW` resolved via read-only ImageFromId with Python
3.11.13. Its historical asset inventory covers 123,236 files and
24,063,148,172 bytes. Image lookup cannot revalidate those files.

The approved diagnostic had a cap of **USD 2** all-in. Recheck rates,
historical holds and hardware availability before admission. Allow one cached
image worker, no builds, retries, policy calls or remote writes. At the
[historical rates](../../coppertop/mechanism_cloud.py), 900 seconds including
startup and cleanup on L40S, four cores and 64 GiB with a 1.75 multiplier
would cost about USD 1.16 for compute. This was an early compute estimate. The actual reservation above used authenticated sandbox rates.
Use local recorded inputs, revalidate source and assets, and run two fresh
isolated processes with the same reset and fixed 16 controls. Compare reset,
raw arrays, flags and clock against execute16, and compare the eight audited
components across processes. Stop at first mismatch or timeout. Close each
simulator, terminate the owned worker, stop its App and verify zero live
containers and Sandboxes. A pass would establish bounded repeatability only.

## Original offline inventory before R2 access

| Evidence at repository revision 973da17 | Finding |
|---|---|
| [Performance plan](../performance-eval.md) and [later pilot inventory](../mechanism-feasibility.md) | The earlier zero-rollout status predates the four-rollout aggregate. Report `b9fd2fa7473a…` lacks trajectories. [Collector #6](https://github.com/vu1n/coppertop/pull/6) at 70d9f73 implements replay. No passing live parity receipt was located. |
| [Modal recording history](../full-rollout-recording.md) and [archive identities](../../manifests/clef-recovery/dev-archive-identities.json) | The four-control acceptance is too short. One full archive was lost. Later DEV1150 execute16 and execute8 archives were rehashed on the Mac on October 11. Only identities and receipt hashes are available here. No local raw archive, verified release closure or pinned RoboCasa environment. |
| [Later comparison](../clef-training-data.md) | Eight actions and nine states reportedly match before divergence. Both episodes succeeded. One initialization, zero labelled intervention pairs. Shared visible states cannot establish controller or RNG equality. |
| [RunPod](../runpod-execution.md) | CPU inventory and storage checks are separate from a restored simulator rollout. The setup proposal and prior Modal holds confer no authority here. |

## Original synthetic check

Use CoffeeSetupMug DEV1150 execute16, the smaller archive with a full first
queue. At 200 ms of simulator time, observation 4 follows actions 0–3 and
precedes action 4. The proposed causal history is [0, 0, 2, 4] with first
entry padded. This is a derived view between queries. The prefix outcome is
unknown. Keep the future queue, terminal information and reviewer labels out
of candidate inputs. Capture remains unassessed and execution unscored under
the [quality rules](../quality.md).

**Synthetic check only.** A fresh integer integrator reproduced reset and
all 16 controls exactly, including flags, clock and eight component hashes.
The sampled scalar observations matched the native tape. Injected controller
drift was detected at the first affected step. The source digest stayed fixed.
This exercise covers neither real camera bytes nor Xiaomi preprocessing.
See the [initial synthetic manifest and comparison](report.json).

**Reopen only with evidence.** Verify archive SHA-256 and release closure,
then match original raw state, RGB, task, sampled history and queued action
bytes against the pinned reset and replay. Require exact audited frames
0–4 and frozen continuation 5–16, including controller, RNG and observables.
Report the first field and step on divergence and stop. Matching would
establish bounded feasibility only. No counterfactual is admitted today.
Any later fork must preserve the parent and regenerate all dependent views
and labels after the boundary.

## Reproduction

For the observed comparison, use the two SHA-256-named tar files in
`.local/` and the isolated environment with the pinned core packages.
Temporary extraction uses local scratch and is removed on exit.

```sh
.local/check-env/bin/python tools/compare_dev1150.py .local | diff -u docs/replay-review/observed.json -
```

With Pillow available, run the image comparison separately. The saved
output records Pillow 13.0.0.

```sh
python tools/compare_dev1150.py .local --crop
python -m unittest discover -s tests -p 'test_task_trace.py' -v
```

### Earlier fixture checks

From the repository root, using the existing local Python packages only
(Python 3.12.14, NumPy 2.3.5 here, outside the pinned loader environment).

```sh
python -m venv --without-pip --system-site-packages .venv
.venv/bin/python -m coppertop.replay_review | diff -u docs/replay-review/report.json -
PYTHONPATH=tests .venv/bin/python -m unittest test_replay_review test_mechanism test_official_recording.DiagnosticTests -v
.venv/bin/python -m unittest discover -s tests -v
```

The focused tests cover corruption, a missing action, a one-frame shift,
seed mismatch, truncation and future data exposure. They also check that the
source stays byte-identical on both successful and rejected comparisons.
The generator reproduces this inventory snapshot and the synthetic check.
It does not probe remote storage or certify a newly supplied archive.

All 21 focused checks passed and the report reproduced byte for byte.
Full discovery ran 624 tests with 16 skips, 22 errors and 3 failures.
The same tests errored or failed in the initial 616-test run. PyArrow, PyAV,
Modal and Requests were unavailable in this environment.
