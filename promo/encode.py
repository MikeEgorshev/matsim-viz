"""MP4 (H.264 + AAC) of the promo video: the frames of capture.py and the voice lines of one language.

Blender makes the file with its video sequencer, thus a separate ffmpeg is not necessary:

    blender -b --factory-startup --python-exit-code 1 -P promo/encode.py -- --frames <frames folder> --lang en --out <file.mp4> [--kbps 9000] [--size 1280x720]

Each voice line promo/audio/<lang><n>.mp3 starts at the scene start that capture.py wrote to promo/timeline.json.
"""
import glob
import json
import os
import sys

import bpy

ARGS = sys.argv[sys.argv.index('--') + 1:]
opt = lambda k, d=None: ARGS[ARGS.index(k) + 1] if k in ARGS else d
HERE = os.path.dirname(os.path.abspath(__file__))
frames, lang, out = os.path.abspath(opt('--frames')), opt('--lang', 'en'), os.path.abspath(opt('--out'))
tl = json.load(open(os.path.join(HERE, 'timeline.json')))
files = sorted(glob.glob(os.path.join(frames, 'f_*.jpg')))
assert len(files) == round(tl['total'] * tl['fps']), (len(files), tl)   # a capture that stopped early gives a short video

sc = bpy.context.scene
W, H = (int(v) for v in opt('--size', '1920x1080').split('x'))   # 1280x720 with --kbps 3500: a copy under 30 MiB
sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = W, H, 100
sc.render.fps = tl['fps']
se = sc.sequence_editor_create()
strips = se.strips if hasattr(se, 'strips') else se.sequences
img = strips.new_image(name='img', filepath=files[0], channel=1, frame_start=1)
for f in files[1:]:
    img.elements.append(os.path.basename(f))
for i, start in enumerate(tl['starts']):
    strips.new_sound(name=f'voice{i + 1}', filepath=os.path.join(HERE, 'audio', f'{lang}{i + 1}.mp3'), channel=2 + i,
                     frame_start=1 + round(start * tl['fps']))
sc.frame_start, sc.frame_end = 1, len(files)
sc.render.use_sequencer = True
sc.render.image_settings.file_format = 'FFMPEG'
ff = sc.render.ffmpeg
kbps = int(opt('--kbps', 9000))                           # the thin lines of a map need many bits: quality mode gives 35 Mbit/s
ff.format, ff.codec, ff.constant_rate_factor, ff.ffmpeg_preset = 'MPEG4', 'H264', 'NONE', 'BEST'
ff.video_bitrate, ff.minrate, ff.maxrate, ff.buffersize = kbps, 0, kbps * 2, kbps * 2
ff.audio_codec, ff.audio_bitrate, ff.audio_channels, ff.audio_mixrate = 'AAC', 192, 'STEREO', 48000
sc.view_settings.view_transform = 'Standard'              # the frames are final: no second tone mapping
base = os.path.splitext(out)[0] + '_'
sc.render.filepath = base
bpy.ops.render.render(animation=True)
made = sorted(glob.glob(glob.escape(base) + '*.mp4'), key=os.path.getmtime)
os.replace(made[-1], out)                                  # Blender adds the frame range to the name
print('MP4', out, len(files), 'frames', lang)
