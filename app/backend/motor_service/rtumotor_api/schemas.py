"""Motor HTTP configuration. Defaults describe the test fixture, not a verified instrument."""
import re
from typing import Annotated, Literal
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator


def _reject_boolean(value):
    # A JSON switch must not be interpreted as a 0/1 degree command or ratio.
    if isinstance(value, bool):
        raise ValueError("电机数值参数不接受布尔开关")
    return value


MotorNumber = Annotated[float, BeforeValidator(_reject_boolean)]


class MotorProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)
    transport: Literal["simulator", "serial"] = "simulator"
    # Both hardware paths carry 8E1 RTU. Direct BLE never opens a COM port.
    serial_link: Literal["auto", "usb", "bluetooth", "ble_direct"] = "auto"
    bluetooth_address: str | None = Field(default=None, pattern=r"^[0-9A-F]{12}$")
    port: str | None = Field(default=None, pattern=r"^COM[1-9][0-9]{0,2}$")
    address: int = Field(default=1, ge=1, le=247, strict=True)
    baud_rate: Literal[9600, 19200, 38400, 57600, 115200] = 19200
    response_timeout_s: MotorNumber = Field(default=.2, ge=.02, le=5)
    resolution: int = Field(default=76800, ge=1, le=0xffffffff, strict=True)
    motor_teeth: int = Field(default=100, ge=1, le=10000, strict=True)
    # Current CCD-III candidate: 7,680,000 MMS/rev / 30 MMS/pulse.
    # 384,000 ppr (20 MMS/pulse) remains a supported commissioning choice.
    pulses_per_motor_rev: int = Field(default=256000, ge=1, le=0x7fffffff, strict=True)
    gear_ratio: MotorNumber = Field(default=1.0, ge=0.000001, le=100000)
    direction: Annotated[Literal[-1, 1], BeforeValidator(_reject_boolean)] = 1
    zero_pulse: int = Field(default=0, ge=-0x80000000, le=0x7fffffff, strict=True)
    min_angle_deg: MotorNumber = Field(default=0, ge=-360, le=360)
    max_angle_deg: MotorNumber = Field(default=90, ge=-360, le=360)
    backlash_pulses: int = Field(default=0, ge=0, le=3200, strict=True)
    # Simulator compatibility retains direct/local_backlash; all real sessions
    # are restricted to the instrument's via_zero startup/reference policy.
    reverse_policy: Literal["direct", "local_backlash", "via_zero"] = "direct"
    home_confirmation: Literal["unconfigured", "operator"] = "unconfigured"
    home_release_pulses: int = Field(default=1000, ge=1, le=0x7fffffff, strict=True)
    move_timeout_s: MotorNumber = Field(default=30, ge=.1, le=300)
    stop_timeout_s: MotorNumber = Field(default=3, ge=.1, le=30)
    poll_interval_s: MotorNumber = Field(default=.1, ge=.02, le=2)
    settle_time_s: MotorNumber = Field(default=.2, ge=.05, le=10)
    calibration_id: str = Field(default="", max_length=200)
    motion_verified: bool = Field(default=False, strict=True)
    status_max_age_s: MotorNumber = Field(default=3, ge=.5, le=30)

    @model_validator(mode="before")
    @classmethod
    def instrument_defaults(cls, values):
        if isinstance(values, dict) and values.get("transport") == "serial":
            values = dict(values)
            values.setdefault("serial_link", "bluetooth")
            if values["serial_link"] == "ble_direct":
                values.setdefault("response_timeout_s", 1)
                address = values.get("bluetooth_address")
                if isinstance(address, str):
                    address = address.strip().upper()
                    if not re.fullmatch(r"[0-9A-F]{12}|[0-9A-F]{2}([:-])[0-9A-F]{2}(?:\1[0-9A-F]{2}){4}", address):
                        raise ValueError("蓝牙地址应为 12 位十六进制数字，或按两位一组用相同的分隔符连接")
                    values["bluetooth_address"] = address.replace(":", "").replace("-", "")
            values.setdefault("reverse_policy", "via_zero")
            values.setdefault("home_confirmation", "operator")
        return values

    @model_validator(mode="after")
    def consistent(self):
        direct = self.serial_link == "ble_direct"
        if direct and (self.transport != "serial" or self.port is not None or
                       self.bluetooth_address in (None, "000000000000", "FFFFFFFFFFFF")):
            raise ValueError("蓝牙直连需要单独指定有效设备地址，不使用 COM 口")
        if not direct and self.bluetooth_address is not None:
            raise ValueError("仅蓝牙直连可以指定设备地址")
        if self.transport == "serial":
            if self.serial_link not in ("bluetooth", "ble_direct"):
                raise ValueError("本项目真机只允许蓝牙虚拟串口或蓝牙直连")
            if (self.reverse_policy != "via_zero" or self.home_confirmation != "operator"
                    or self.home_release_pulses != 1000 or self.backlash_pulses != 0):
                raise ValueError("真机必须采用开机参考确认、退让1000脉冲、反向经逻辑零点的规则")
        if self.min_angle_deg >= self.max_angle_deg:
            raise ValueError("min_angle_deg must be smaller than max_angle_deg")
        mms = self.resolution * self.motor_teeth
        if mms % self.pulses_per_motor_rev or not 1 <= self.pulse_length <= 3840000:
            raise ValueError("resolution * motor_teeth / pulses_per_motor_rev must be an integer pulse length in 1..3840000")
        if self.reverse_policy != "local_backlash" and self.backlash_pulses:
            raise ValueError("backlash_pulses is only valid with reverse_policy='local_backlash'")
        if self.reverse_policy == "via_zero":
            if self.min_angle_deg != 0:
                raise ValueError("via_zero requires a nonnegative working range starting at logical zero")
            if self.home_confirmation == "unconfigured" and self.motion_verified:
                raise ValueError("verified via_zero motion requires an explicit startup home confirmation method")
        if self.transport == "serial" and not direct and self.port is None:
            raise ValueError("An explicit motor COM port is required")
        if self.transport == "serial" and self.motion_verified:
            required = {"serial_link", "bluetooth_address" if direct else "port", "address", "baud_rate", "resolution", "motor_teeth",
                        "pulses_per_motor_rev", "gear_ratio", "direction", "zero_pulse", "min_angle_deg",
                        "max_angle_deg", "backlash_pulses", "reverse_policy", "home_confirmation",
                        "home_release_pulses"}
            if required - self.model_fields_set or not self.calibration_id.strip():
                raise ValueError("Verified motion requires explicit commissioning parameters and calibration_id")
        return self

    @property
    def pulse_length(self) -> int:
        return self.resolution * self.motor_teeth // self.pulses_per_motor_rev


class MotorMove(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    angle_deg: MotorNumber
    correlation_id: str = Field(default="", max_length=120)


class MotorJog(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    delta_deg: MotorNumber
    correlation_id: str = Field(default="", max_length=120)


class MotorParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # RtuMotor UI bounds. CurrentSet is additionally intersected with driver limits.
    current_set: int | None = Field(default=None, ge=20, le=100, strict=True)
    current_low: int | None = Field(default=None, ge=30, le=100, strict=True)
    # The real instrument's 23.4375 rpm setting is below RtuMotor's old raw
    # lower bound. Accept the protocol's smaller raw values without asserting
    # mechanical safety; upper commissioning bounds remain conservative.
    velocity_set: int | None = Field(default=None, ge=1, le=1000, strict=True)
    velocity_start: int | None = Field(default=None, ge=1, le=50, strict=True)


class MotorCoordinate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    angle_deg: MotorNumber = 0
    reference_note: str = Field(min_length=1, max_length=500)


class MotorNativeMove(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit: Literal["pulse", "mms"]
    value: str = Field(pattern=r"^-?(0|[1-9][0-9]{0,18})$", description="Exact signed integer as a decimal string; no JSON floating-point conversion")
    correlation_id: str = Field(default="", max_length=120)

    @model_validator(mode="after")
    def valid_integer(self):
        bits = 32 if self.unit == "pulse" else 64
        if not -(1 << (bits - 1)) <= int(self.value) < (1 << (bits - 1)):
            raise ValueError(f"value must fit signed {bits}-bit coordinates")
        return self


class MotorNativeCoordinate(MotorNativeMove):
    reference_note: str = Field(min_length=1, max_length=500)


class MotorReferenceNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference_note: str = Field(min_length=1, max_length=500)


class MotorHomeConfirmation(MotorReferenceNote):
    release_pulses: int = Field(ge=1, le=0x7fffffff, strict=True)


class MotorPulseLength(MotorReferenceNote):
    pulse_length: int = Field(ge=1, le=3840000, strict=True)
