"""Read the subset of EDF and EDF+ used by the AirSense card."""
from array import array
from datetime import datetime, timedelta
import math
import sys


class EDF:
    def __init__(self, path):
        self.data = path.read_bytes()
        data = self.data
        self.start = datetime.strptime(data[168:184].decode(), "%d.%m.%y%H.%M.%S")
        self.seconds = float(data[244:252])
        count = int(data[252:256])
        self.offset = int(data[184:192])
        if not (0 < count <= 256 and self.offset == 256 * (count + 1)
                and math.isfinite(self.seconds) and self.seconds >= 0):
            raise ValueError("Invalid EDF header")
        fields = []
        cursor = 256
        for width in (16, 80, 8, 8, 8, 8, 8, 80, 8, 32):
            fields.append([data[cursor + i*width:cursor + (i+1)*width].strip()
                           for i in range(count)])
            cursor += count * width
        self.labels = [label.decode("ascii", "replace") for label in fields[0]]
        if self.seconds == 0:
            # ResMed event files may carry a checksum channel beside their annotations.
            labels = set(self.labels)
            if "EDF Annotations" not in labels or not labels <= {"EDF Annotations", "Crc16"}:
                raise ValueError("Invalid EDF header")
        self.units = [unit.decode("ascii", "replace") for unit in fields[2]]
        self.limits = list(zip(*[[float(item) for item in field] for field in fields[3:7]]))
        self.samples = [int(item) for item in fields[8]]
        self.stride = 2 * sum(self.samples)
        declared = int(data[236:244])
        if min(self.samples) <= 0 or len(data) < self.offset:
            raise ValueError("Invalid EDF signal layout")
        available, remainder = divmod(len(data) - self.offset, self.stride)
        if remainder or (declared >= 0 and available != declared):
            raise ValueError("Incomplete EDF recording")
        self.records = available

    def blocks(self, signal):
        offset = self.offset + 2 * sum(self.samples[:signal])
        width = 2 * self.samples[signal]
        for record in range(self.records):
            start = offset + record * self.stride
            yield self.data[start:start + width]

    def values(self, signal):
        low, high, digital_low, digital_high = self.limits[signal]
        if digital_high == digital_low:
            raise ValueError("Invalid EDF scaling")
        raw = array("h")
        for block in self.blocks(signal):
            raw.frombytes(block)
        if sys.byteorder != "little":
            raw.byteswap()
        scale = (high - low) / (digital_high - digital_low)
        return [low + (value - digital_low) * scale for value in raw]

    def annotations(self):
        for signal, label in enumerate(self.labels):
            if label != "EDF Annotations":
                continue
            for block in self.blocks(signal):
                for item in block.split(b"\0"):
                    stamp, *labels = item.split(b"\x14")
                    if not labels:
                        continue
                    onset, _, duration = stamp.partition(b"\x15")
                    try:
                        when = self.start + timedelta(seconds=float(onset))
                        length = float(duration or b"0")
                    except (ValueError, OverflowError):
                        continue
                    for name in labels:
                        if name:
                            yield when, length, name.decode("utf-8", "replace")


def nightly_summary(edf):
    labels = {label.lower(): i for i, label in enumerate(edf.labels)}
    fields = {"ahi": ("ahi",), "minutes": ("duration",),
              "leak95": ("leak.95", "leak.95th"), "pressure95": ("press.95", "maskpress.95")}
    values = {}
    for key, aliases in fields.items():
        for alias in aliases:
            if alias in labels:
                index = labels[alias]
                if edf.samples[index] != 1:
                    continue
                unit = edf.units[index].lower().replace(" ", "")
                scale = 60 if (key == "leak95" and unit == "l/s") or (
                    key == "minutes" and unit in ("h", "hr")) else 1
                values[key] = [round(value * scale, 2) if math.isfinite(value) and value >= 0
                               else None for value in edf.values(index)]
                break
    for record in range(edf.records):
        row = {key: series[record] for key, series in values.items()}
        if row.get("minutes") == 0 or not any(value is not None for value in row.values()):
            continue
        # The date in the dashboard is the morning ending the noon-to-noon day.
        day = edf.start.date() + timedelta(days=record + 1)
        yield day.isoformat(), row
