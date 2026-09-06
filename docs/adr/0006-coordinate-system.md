# ADR 0006: Canonical coordinate system

## Status

Accepted.

## Context

Wayland desktops have logical layout coordinates, device pixels, screenshot pixels, and possibly
downscaled pixels transmitted to the model. Fractional scale, rotation, and multi-monitor origins
make direct pixel arithmetic unsafe. A measured monitor had logical origin `(3440,172)`, scale 1.6,
logical size 1600x1000, and device size 2560x1600.

`grim -g` consumes global logical coordinates. Its `-s` value is image pixels per logical unit;
without an explicit scale it produces device pixels. Rotated outputs are captured in display
orientation.

## Decision

Use global logical coordinates as the sole canonical desktop space. Centralize every scale and
origin conversion in `desktop/coordinates/`. Represent each capture with its global logical source
rectangle, `capture_scale`, `transmit_scale`, and transform.

Map a model point in this order:

```text
transmitted -> captured image -> logical offset -> global logical
```

Specifically, divide by `transmit_scale`, divide by `capture_scale`, then add the source origin.
Resolve the resulting global point to an enabled monitor and express absolute pointer motion as a
monitor-relative point plus that monitor's logical extent. Clamp only when the caller requests it.

Validate image dimensions against logical size and capture scale. Require capture backends to
return images in display orientation; retain transform metadata for validation and observability.

## Consequences

- Pointer and screenshot coordinates remain invertible across transmit downscaling.
- Negative and offset monitor origins do not need special cases outside one module.
- Per-output absolute pointer binding preserves exact logical mapping.
- Rotated output dimensions are validated rather than silently reinterpreted.
- Other modules must not multiply or divide coordinates by display scales.

## Alternatives considered

- **Device pixels as canonical:** rejected because compositor geometry and `grim -g` use logical
  coordinates.
- **Screenshot pixels as canonical:** rejected because capture and transmission scales vary between
  observations.
- **Per-backend conversion:** rejected because duplicated arithmetic would drift across input,
  capture, and compositor paths.
- **Assume origin zero and scale one:** rejected by measured fractional and offset layouts.
