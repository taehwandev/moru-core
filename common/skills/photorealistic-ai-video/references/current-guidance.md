---
keyflow_id: sys_common_photorealistic_ai_video_guidance
status: review
type: ai-generated
---

# Photorealistic AI Video & Image Guidance

On-demand shot-authoring and frame-review reference for generative
photorealistic video and still images. Keep all direction provider-neutral and
expressed in observable camera, physical, and lighting terms.

## 1. First Frame And Keyframe Gate

- Treat frame one as the visual contract for the entire shot: verify framing,
  subject identity, wardrobe, background geometry, and light direction on the
  opening frame before judging later motion or generating adjacent cuts.
- For video, also inspect at least one peak-motion frame and the closing frame
  to catch identity drift, background warping, or sudden exposure shifts.
- Do not spend batch or high-cost final renders on a shot whose opening still
  or preview frame fails spatial, anatomical, or lighting checks.

## 2. Space, Orientation, Hands, And Feet

- **Spatial coherence**: Background architecture, props, and horizon lines stay
  rigid and consistent with camera parallax; objects do not merge or vanish
  behind moving subjects.
- **Orientation and eyeline**: Subject facing direction, screen-left/right
  travel, and gaze direction match the scene geography and stay consistent
  across cuts.
- **Feet and ground contact**: Feet plant cleanly on the supporting surface
  with matching contact shadows; reject foot skating, hovering, or sinking into
  floors and stairs.
- **Hands and interaction**: Count and articulate fingers, wrists, and grip
  geometry whenever hands enter the frame or hold props; simplify hand actions
  or framing if motion causes repeated finger fusion or joint bending errors.

## 3. Lens And Camera Optics

- Choose an explicit optical perspective (e.g., wide environmental, normal
  narrative, short telephoto portrait) and keep perspective distortion natural
  for that focal length.
- Depth of field should fall off smoothly with distance from the focal plane;
  avoid artificial cutout blur or uniform razor-sharpness from foreground to
  infinity.
- Motivate camera movement (static lock-off, subtle handheld breathing,
  measured dolly or pan) and preserve natural motion blur matching shutter
  speed rather than crisp, strobing frames.

## 4. Light And Shadow

- Establish a clear primary light direction and source (daylight window,
  overcast sky, practical lamp, street fixture) that explains highlights and
  falloff across both subject and environment.
- Require grounded cast shadows and ambient occlusion where subjects meet
  floors, walls, furniture, or props.
- Specular reflections on eyes, skin, glass, metal, and wet surfaces must agree
  on source direction and color temperature.

## 5. Skin And Surface Texture

- Preserve natural skin micro-texture—subtle pores, fine creases, uneven tone,
  and soft subsurface scattering at ears, nose, and fingers.
- Reject waxy, airbrushed, plastic, or overly sharpened synthetic skin and
  painted-on hair strands.
- Keep fabric weave, wood grain, foliage, and concrete imperfections readable
  without high-frequency shimmer or crawling patterns across frames.

## 6. Weight And Physical Motion

- Bodies, garments, hair, and held objects must show mass, gravity, and
  inertia: footsteps transfer weight through hips and shoulders, and cloth or
  hair settles with delayed follow-through.
- Reject floaty drift, elastic stretching, sudden teleporting limbs, or rigid
  props that ignore acceleration and wind.

## 7. Color And Tonal Grade

- Maintain natural white balance and restrained saturation so skin tones stay
  lifelike under the scene's light temperature.
- Preserve smooth highlight roll-off and readable shadow density without
  crushed blacks, neon oversaturation, or artificial HDR halos.
- Hold color temperature, contrast, and film grain consistent across the whole
  clip and between matched shots in the same scene.
