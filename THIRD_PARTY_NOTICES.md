# Third-party notices

Super Speech's Electron application and original source code are MIT licensed.
The installer is an aggregate that also contains a separate frozen speech
engine and model assets under their respective licenses.

## Speech engine

- `kokoro-onnx` is MIT licensed by thewh1teagle
- Kokoro-82M model weights and voice data are Apache-2.0 licensed by hexgrad
- `phonemizer-fork` is GPL-3.0 licensed by the Phonemizer contributors
- eSpeak NG code and data are GPL-3.0-or-later licensed by the eSpeak NG contributors
- ONNX Runtime is MIT licensed by Microsoft
- NumPy is BSD-3-Clause licensed with separately licensed bundled components
- python-sounddevice is MIT licensed by Matthias Geier
- sherpa-onnx is Apache-2.0 licensed by the sherpa-onnx contributors
- Piper Alba uses the University of Edinburgh's Alba Scottish English dataset,
  licensed CC BY 4.0. Its model card is included in the Alba model directory
- `ptts` 0.4.1 is MIT OR Apache-2.0 licensed by Laurent Mazare and Gradium;
  Super Speech uses it under MIT. Its license files are included inside the
  frozen engine directory
- [Chotu-TTS v0.3](https://huggingface.co/KingNish/Chotu-TTS-v0.3/tree/cb381cebf3b28d32156789dd3f43fe87f6c2c764)
  by KingNish is Apache-2.0 licensed. The unquantized (fp32) ONNX
  model, vocabulary and eight voice vectors are used without modification
- Phonon 31m English (`gradium/phonon-31m-en`, revision
  `541f5752bc3c79583068bb205bfda5eb39aaa08a`) is Gradium's model. Its weights,
  tokenizer, and stock voice are Apache-2.0 licensed and used without
  modification. Phonon builds on Kyutai's Pocket TTS and Mimi codec

Alba attribution and model sources:

- https://datashare.ed.ac.uk/handle/10283/3270
- https://creativecommons.org/licenses/by/4.0/
- https://huggingface.co/rhasspy/piper-voices/blob/main/en/en_GB/alba/medium/MODEL_CARD
- https://github.com/k2-fsa/sherpa-onnx

Phonon sources:

- https://huggingface.co/gradium/phonon-31m-en
- https://github.com/gradium-ai/xn-ptts
- https://www.apache.org/licenses/LICENSE-2.0

The frozen engine combines with the GPL phonemization components and is
distributed under GPLv3-compatible terms. The Electron application remains a
separate process and communicates with the engine through files in the user's
Super Speech runtime directory.

Full dependency license files are included inside the frozen engine directory.
Corresponding Super Speech source and build instructions are available at
https://github.com/reasonmethis/super-speech. Upstream sources are available at:

- https://github.com/thewh1teagle/kokoro-onnx
- https://huggingface.co/hexgrad/Kokoro-82M
- https://github.com/bootphon/phonemizer
- https://github.com/espeak-ng/espeak-ng
- https://github.com/microsoft/onnxruntime
- https://github.com/numpy/numpy
- https://github.com/spatialaudio/python-sounddevice
