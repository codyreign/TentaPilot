"""Local SAPI pipe helper. Uses only a bounded memory stream, never device I/O."""

import array
import os
import sys
import time
import comtypes.client as com
import win32gui
import win32event

com.gen_dir = None


def library():
    return com.GetModule(("{C866CA3A-32F7-11D2-9602-00C04F8EE628}", 5, 4))


def names():
    sp = library()
    voices = com.CreateObject(sp.SpObjectTokenCategory)
    voices.SetId(r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech\Voices", False)
    items = voices.EnumerateTokens()
    return [items.Item(i).GetDescription() for i in range(items.Count)]


class Phrases:
    def __init__(self):
        self.words = []
        self.done = self.failed = False

    def Recognition(self, this, stream, at, kind, result):
        phrase = result.PhraseInfo
        if phrase.Rule.EngineConfidence < 0.40:
            self.failed = True
        else:
            self.words.append(phrase.GetText())

    def FalseRecognition(self, *args):
        self.failed = True

    def EndStream(self, *args):
        self.done = True


def transform(mode, data):
    sp = library()
    audio = com.CreateObject(sp.SpMemoryStream)
    fmt = com.CreateObject(sp.SpAudioFormat)
    fmt.Type = sp.SAFT24kHz16BitMono
    audio.Format = fmt
    if mode == "speak":
        voice = com.CreateObject(sp.SpVoice)
        voice.AllowAudioOutputFormatChangesOnNextSet = False
        voice.AudioOutputStream = audio
        label = os.environ.get("TENTAPILOT_VOICE")
        if label:
            choices = voice.GetVoices()
            match = [
                choices.Item(i) for i in range(choices.Count) if choices.Item(i).GetDescription() == label
            ]
            if len(match) != 1:
                raise ValueError
            voice.Voice = match[0]
        voice.Speak(data.decode(), sp.SVSFIsNotXML)
        return bytes(audio.GetData())
    audio.SetData(array.array("B", data))
    speech = com.CreateObject(sp.SpInprocRecognizer)
    speech.AudioInputStream = audio
    context = speech.CreateRecoContext()
    sink = Phrases()
    events = com.GetEvents(context, sink, interface=sp._ISpeechRecoContextEvents)
    context.EventInterests = sp.SRERecognition | sp.SREFalseRecognition | sp.SREStreamEnd
    grammar = context.CreateGrammar(1)
    grammar.DictationLoad()
    grammar.DictationSetState(sp.SGDSActive)
    deadline = time.monotonic() + 5 + len(data) / 48000
    try:
        while not sink.done and not sink.failed and time.monotonic() < deadline:
            # Local SAPI posts window messages. Waiting for COM calls alone
            # misses the recognition and end-of-stream notifications.
            win32event.MsgWaitForMultipleObjects((), False, 250, 0x04FF)
            win32gui.PumpWaitingMessages()
    finally:
        events.disconnect()
    return " ".join(sink.words).encode() if sink.done and not sink.failed else b""


def main(args):
    if (
        args not in (["speak"], ["hear"])
        or not sys.stdin
        or not sys.stdout
        or sys.stdin.isatty()
        or sys.stdout.isatty()
    ):
        return 2
    maximum = 8192 if args[0] == "speak" else 600 * 48000
    data = sys.stdin.buffer.read(maximum + 1)
    if not 1 <= len(data) <= maximum:
        return 3
    sys.stdout.buffer.write(transform(args[0], data))
    return 0
