"""List Windows playback endpoints and open their WASAPI loopback analogues."""

from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter_ns

import pyaudiowpatch as pa


BLOCK_SECONDS = 0.16


class CaptureError(RuntimeError):
    """The selected playback endpoint could not supply a continuous stream."""


@dataclass(frozen=True)
class Output:
    """Pair from one PortAudio device enumeration (indices are not persistent)."""

    name: str
    index: int
    loopback: int
    rate: int
    channels: int
    playback_channels: int
    default: bool


def _outputs(audio):
    host = audio.get_host_api_info_by_type(pa.paWASAPI)
    devices = list(audio.get_device_info_generator())
    outputs = []
    for device in devices:
        if device['hostApi'] != host['index'] or not device['maxOutputChannels']:
            continue
        if device['isLoopbackDevice']:
            continue
        # Only accept a unique exact analogue. Prefix lookups can select a
        # different endpoint when, for example, two speakers share a name.
        name = device['name']
        loopbacks = [item for item in devices if item['hostApi'] == host['index']
                     and item['isLoopbackDevice'] and item['name'] == f'{name} [Loopback]']
        same_name = sum(item['hostApi'] == host['index'] and item['maxOutputChannels'] > 0
                        and item['name'] == name for item in devices)
        if len(loopbacks) != 1 or same_name != 1:
            continue
        loopback = loopbacks[0]
        if loopback['maxInputChannels']:
            outputs.append(Output(name, device['index'], loopback['index'], int(loopback['defaultSampleRate']),
                                  loopback['maxInputChannels'], device['maxOutputChannels'],
                                  device['index'] == host['defaultOutputDevice']))
    return outputs


def available_outputs():
    """Take a fresh PortAudio snapshot and return only WASAPI playback pairs."""
    with pa.PyAudio() as audio:
        return _outputs(audio)


@contextmanager
def open_capture(selected, submit, fail):
    """Yield an active input stream; output callbacks receive data or one gap reason.

    submit receives interleaved little-endian signed 16-bit PCM and arrival time
    in monotonic nanoseconds. False stops delivery. The caller owns draining.
    """
    def callback(data, frames, _timing, flags):
        if flags & (pa.paInputOverflow | pa.paInputUnderflow):
            fail('Драйвер сообщил о пропуске аудио.')
            return None, pa.paAbort
        if not data or len(data) != frames * selected.channels * 2:
            fail('Драйвер вернул неполный блок аудио.')
            return None, pa.paAbort
        return None, pa.paContinue if submit(data, perf_counter_ns()) else pa.paAbort

    with pa.PyAudio() as audio:
        if not any(item.name == selected.name and item.index == selected.index
                   and item.loopback == selected.loopback and item.rate == selected.rate
                   and item.channels == selected.channels for item in _outputs(audio)):
            raise CaptureError('Выбранный выход изменился или недоступен. Обновите список.')
        try:
            stream = audio.open(input=True, input_device_index=selected.loopback, start=False,
                                format=pa.paInt16, channels=selected.channels, rate=selected.rate,
                                frames_per_buffer=round(selected.rate * BLOCK_SECONDS), stream_callback=callback)
        except OSError as error:
            raise CaptureError(f'Не удалось открыть выход: {error}') from error
        try:
            stream.start_stream()
            yield stream
        finally:
            stream.close()
