---
name: photorealistic-ai-video
description: "Photorealistic AI Video & Image: Use when directing, prompting, generating, or reviewing photorealistic AI video shots or still images."
keyflow_id: sys_common_photorealistic_ai_video_skill
status: review
type: ai-generated
required_contract: core
metadata:
  internal: true
---

# Photorealistic AI Video & Image

Use only when creating, prompting, or reviewing generative photorealistic video
shots or still images. Keep this card out of ordinary code, media-player UI,
upload/resize pipelines, or stylized/non-photorealistic art work.

## Read

The core rules below are the required contract. Open
`references/current-guidance.md` only when you need the detailed shot-review
checklist for lens, light, skin, weight, color, or spatial continuity.

For player rendering, timeline seek, or canvas output checks, use
`common/skills/ui-visual-verification/SKILL.md`. For multi-round keep lists and
baseline comparisons, use
`workflows/skills/feature-implementation/references/visible-output.md`.

## Must

- **Check the first frame first**: Inspect the opening frame (and key transition
  frames) directly before accepting a shot or generating follow-up clips. Lock
  subject identity, framing, pose, and lighting from frame one.
- **Verify space, orientation, hands, and feet**: Confirm consistent 3D layout,
  camera-to-subject facing and eyelines, planted feet with ground contact, and
  anatomically plausible hands and limbs across motion without clipping,
  sliding, or floating.
- **Ground lens and light**: Specify or verify a plausible focal length, natural
  depth-of-field falloff, and motivated light direction with matching cast
  shadows and contact occlusion across every surface.
- **Preserve realistic skin, weight, and color**: Require natural skin texture
  and fabric grain (not waxy or over-sharpened), believable gravity and
  momentum in body/cloth/hair movement, and restrained filmic color with smooth
  highlight roll-off.
- **Stay provider-neutral**: Express direction in photographic and physical
  terms (camera, optics, lighting, staging, motion) rather than vendor-specific
  syntax or model names.

## Stop If

- Only prompt text was reviewed and no generated frame or still was inspected:
  never claim photorealism from prompt wording alone.
- Frame one already breaks identity, spatial layout, ground contact, or light
  direction: reject and revise before spending full-clip or batch renders.

## Verification

Inspect actual rendered frames at readable scale (opening frame plus mid/end
motion frames for video). Report which frames were checked, any remaining
anatomy, physics, lighting, or grade defects, and whether full renders were
deferred.
