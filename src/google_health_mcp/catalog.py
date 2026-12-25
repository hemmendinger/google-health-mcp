"""Every kind of data the Google Health API can read, and what Google allows for each.

This table is the only place that knows which operations, permission, time filter and range limit a data type
has. It follows Google's data-types guide and API description of `CHECKED_REVISION`, and the real API where
`scripts/probe.py` found that behaving differently. What the values are called and which unit they have is in
`shapes.py`.
"""

from __future__ import annotations

import difflib
from dataclasses import KW_ONLY, dataclass
from enum import StrEnum

from .errors import InputError
from .times import shown

#: The revision of Google's API description that this table was checked against.
CHECKED_REVISION = "20261217"


class Op(StrEnum):
    """The read operations of a data type, as Google names them."""

    LIST = "list"
    GET = "get"
    RECONCILE = "reconcile"
    ROLL_UP = "rollUp"
    DAILY_ROLL_UP = "dailyRollUp"


class Shape(StrEnum):
    INTERVAL = "interval"
    SAMPLE = "sample"
    DAILY = "daily"
    SESSION = "session"
    FOOD = "food"


class Channel(StrEnum):
    """The API version that serves a type. Google calls the beta version unstable."""

    V4 = "v4"
    V4BETA = "v4beta"


class TimeFilter(StrEnum):
    """Which field Google lets a request filter on. The builder is in `filters.py`."""

    CIVIL_START = "local start time"
    CIVIL_SAMPLE = "local sample time"
    DATE = "date"
    CIVIL_END = "local end time"
    PHYSICAL_START = "UTC start time, lower bound only"
    NONE = "no time filter"


_FILTER_OF_SHAPE = {
    Shape.INTERVAL: TimeFilter.CIVIL_START,
    Shape.SAMPLE: TimeFilter.CIVIL_SAMPLE,
    Shape.DAILY: TimeFilter.DATE,
    Shape.SESSION: TimeFilter.CIVIL_START,
    Shape.FOOD: TimeFilter.NONE,
}


@dataclass(frozen=True, slots=True)
class DataType:
    """One row of the catalog."""

    id: str
    shape: Shape
    scope: str
    ops: frozenset[Op]
    about: str
    """What the values are, with their unit."""

    _: KW_ONLY
    channel: Channel = Channel.V4
    special_filter: TimeFilter | None = None
    """The time filter, where it is not the usual one of the shape."""
    rollup_days: int = 90
    """The longest range one rollup request may cover."""
    details_by_list: bool = False
    """Whether `get_record_details` serves this type although Google documents no `get` for it."""
    note: str | None = None
    """What is uncertain about this row."""
    unavailable: str | None = None
    """Why this type cannot be read at all. It has no operations then."""
    verified: bool = False
    """Whether the probe has seen a real record of this type."""

    @property
    def time_filter(self) -> TimeFilter:
        return self.special_filter or _FILTER_OF_SHAPE[self.shape]

    @property
    def filter_prefix(self) -> str:
        return self.id.replace("-", "_")

    @property
    def response_key(self) -> str:
        first, *others = self.id.split("-")
        return first + "".join(word.capitalize() for word in others)

    @property
    def is_beta(self) -> bool:
        return self.channel is Channel.V4BETA

    @property
    def has_records(self) -> bool:
        return Op.LIST in self.ops or Op.RECONCILE in self.ops

    @property
    def has_details(self) -> bool:
        """Whether `get_record_details` serves this type."""
        return Op.GET in self.ops or self.details_by_list


_NOTHING: frozenset[Op] = frozenset()
_LIST = frozenset({Op.LIST})
_GET = frozenset({Op.GET})
_RECORDS = frozenset({Op.LIST, Op.RECONCILE})
_ROLLUPS = frozenset({Op.ROLL_UP, Op.DAILY_ROLL_UP})

_ACTIVITY = "activity_and_fitness"
_HEALTH = "health_metrics_and_measurements"
_CYCLE = "reproductive_health"

_WRITE_ONLY = "Google lets other apps add this data, but not read it."

BETA_WARNING = "Google calls this data type beta: it can change or disappear without notice."

CATALOG: tuple[DataType, ...] = (
    # Activity and fitness
    DataType("steps", Shape.INTERVAL, _ACTIVITY, _RECORDS | _ROLLUPS, "Steps taken", verified=True),
    DataType(
        "distance",
        Shape.INTERVAL,
        _ACTIVITY,
        _RECORDS | _ROLLUPS,
        "Distance covered, in metres",
        verified=True,
    ),
    DataType(
        "active-energy-burned",
        Shape.INTERVAL,
        _ACTIVITY,
        _RECORDS | _ROLLUPS,
        "Energy burned by activity, in kilocalories",
        verified=True,
    ),
    DataType(
        "active-zone-minutes",
        Shape.INTERVAL,
        _ACTIVITY,
        _RECORDS | _ROLLUPS,
        "Active Zone Minutes (azm) earned, by heart rate zone: one for a minute in fat burn, two for a "
        "minute in cardio or peak. The time spent in each zone is in time-in-heart-rate-zone",
        verified=True,
    ),
    DataType(
        "time-in-heart-rate-zone",
        Shape.INTERVAL,
        _ACTIVITY,
        _RECORDS | _ROLLUPS,
        "Time spent in each heart rate zone, in minutes",
        verified=True,
    ),
    DataType(
        "sedentary-period",
        Shape.INTERVAL,
        _ACTIVITY,
        _RECORDS | _ROLLUPS,
        "Time spent sedentary, in minutes",
        verified=True,
    ),
    DataType("altitude", Shape.INTERVAL, _ACTIVITY, _RECORDS | _ROLLUPS, "Altitude gained, in metres"),
    DataType(
        "swim-lengths-data",
        Shape.INTERVAL,
        _ACTIVITY,
        _RECORDS | _ROLLUPS,
        "Swimming lengths with stroke type and number of strokes",
        verified=True,
    ),
    DataType(
        "active-minutes",
        Shape.INTERVAL,
        _ACTIVITY,
        _RECORDS | _ROLLUPS,
        "Active minutes by activity level",
        rollup_days=14,
        verified=True,
    ),
    DataType(
        "floors",
        Shape.INTERVAL,
        _ACTIVITY,
        frozenset({Op.RECONCILE}) | _ROLLUPS,
        "Floors climbed",
        verified=True,
    ),
    DataType(
        "total-calories",
        Shape.INTERVAL,
        _ACTIVITY,
        _ROLLUPS,
        "All energy burned, at rest and in activity, in kilocalories",
        rollup_days=14,
        verified=True,
    ),
    DataType(
        "calories-in-heart-rate-zone",
        Shape.INTERVAL,
        _ACTIVITY,
        _ROLLUPS,
        "Energy burned in each heart rate zone, in kilocalories",
        rollup_days=14,
        verified=True,
    ),
    DataType(
        "activity-level",
        Shape.INTERVAL,
        _ACTIVITY,
        _RECORDS,
        "Periods by activity level, from sedentary to very active",
        verified=True,
    ),
    DataType(
        "basal-energy-burned",
        Shape.INTERVAL,
        _ACTIVITY,
        _RECORDS,
        "Energy burned at rest, in kilocalories",
        note="Google accepts requests for this type, but one of its guides says that it does not provide it. "
        "An empty answer does not show that there is no data. total-calories includes this energy.",
    ),
    DataType(
        "exercise",
        Shape.SESSION,
        _ACTIVITY,
        _RECORDS | _GET,
        "Workouts, detected or logged, with their totals",
        verified=True,
    ),
    DataType(
        "daily-vo2-max",
        Shape.DAILY,
        _ACTIVITY,
        _RECORDS,
        "Estimated VO2 max of the day, in ml/kg/min, and the fitness level it stands for",
        verified=True,
    ),
    DataType(
        "vo2-max", Shape.SAMPLE, _ACTIVITY, _RECORDS, "VO2 max measurements, in ml/kg/min", verified=True
    ),
    DataType(
        "run-vo2-max",
        Shape.SAMPLE,
        _ACTIVITY,
        _RECORDS | _ROLLUPS,
        "VO2 max estimated from runs, in ml/kg/min",
        verified=True,
    ),
    # Health metrics and measurements
    DataType(
        "heart-rate",
        Shape.SAMPLE,
        _HEALTH,
        _RECORDS | _ROLLUPS,
        "Heart rate, in beats per minute",
        rollup_days=14,
        verified=True,
    ),
    DataType(
        "core-body-temperature",
        Shape.SAMPLE,
        _HEALTH,
        _RECORDS | _GET | _ROLLUPS,
        "Core body temperature, in degrees Celsius",
    ),
    DataType(
        "weight",
        Shape.SAMPLE,
        _HEALTH,
        _RECORDS | _GET | _ROLLUPS,
        "Body weight, in kilograms",
        verified=True,
    ),
    DataType("body-fat", Shape.SAMPLE, _HEALTH, _RECORDS | _GET | _ROLLUPS, "Body fat, in percent"),
    DataType("blood-glucose", Shape.SAMPLE, _HEALTH, _RECORDS | _GET | _ROLLUPS, "Blood glucose, in mg/dL"),
    DataType("height", Shape.SAMPLE, _HEALTH, _RECORDS | _GET, "Body height, in centimetres"),
    DataType(
        "heart-rate-variability",
        Shape.SAMPLE,
        _HEALTH,
        _RECORDS,
        "Heart rate variability samples (RMSSD), in milliseconds",
        verified=True,
    ),
    DataType(
        "oxygen-saturation",
        Shape.SAMPLE,
        _HEALTH,
        _RECORDS,
        "Blood oxygen saturation (SpO2) samples, in percent",
        verified=True,
    ),
    DataType(
        "respiratory-rate-sleep-summary",
        Shape.SAMPLE,
        _HEALTH,
        _RECORDS,
        "Breathing rate of one night, overall and by sleep stage, in breaths per minute",
        verified=True,
    ),
    DataType(
        "daily-resting-heart-rate",
        Shape.DAILY,
        _HEALTH,
        _RECORDS,
        "Resting heart rate of the day, in beats per minute",
        verified=True,
    ),
    DataType(
        "daily-heart-rate-variability",
        Shape.DAILY,
        _HEALTH,
        _RECORDS,
        "Heart rate variability of the day, in milliseconds",
        verified=True,
    ),
    DataType(
        "daily-oxygen-saturation",
        Shape.DAILY,
        _HEALTH,
        _RECORDS,
        "Average blood oxygen saturation (SpO2) during sleep, in percent, dated by the UTC date the sleep "
        "ended. spo2_ci_low_pct and spo2_ci_high_pct are a confidence interval, not the lowest and highest "
        "reading: for those see oxygen-saturation. spo2_sd_30d_pct is how much the averages of the last 7 "
        "to 30 days vary",
        verified=True,
    ),
    DataType(
        "daily-respiratory-rate",
        Shape.DAILY,
        _HEALTH,
        _RECORDS,
        "Breathing rate during sleep, in breaths per minute",
        verified=True,
    ),
    DataType(
        "daily-sleep-temperature-derivations",
        Shape.DAILY,
        _HEALTH,
        _RECORDS,
        "Skin temperature during sleep and the wearer's baseline, in degrees Celsius",
        verified=True,
    ),
    DataType(
        "daily-heart-rate-zones",
        Shape.DAILY,
        _HEALTH,
        _RECORDS,
        "Limits of the wearer's heart rate zones on that day, in beats per minute",
        verified=True,
    ),
    # Sleep
    DataType(
        "sleep",
        Shape.SESSION,
        "sleep",
        _RECORDS | _GET,
        "Sleep sessions with their stages; a session belongs to the date it ends",
        special_filter=TimeFilter.CIVIL_END,
        verified=True,
    ),
    # ECG and irregular rhythm notifications
    DataType(
        "electrocardiogram",
        Shape.SESSION,
        "ecg",
        _LIST,
        "ECG readings with their classification and waveform",
        special_filter=TimeFilter.PHYSICAL_START,
        details_by_list=True,
    ),
    DataType(
        "irregular-rhythm-notification",
        Shape.SESSION,
        "irn",
        _LIST,
        "Irregular heart rhythm notifications with the heartbeats behind them",
        details_by_list=True,
    ),
    # Nutrition
    DataType(
        "nutrition-log",
        Shape.SESSION,
        "nutrition",
        _RECORDS | _GET | _ROLLUPS,
        "Logged food, with energy in kilocalories and nutrients in grams",
    ),
    DataType(
        "hydration-log",
        Shape.SESSION,
        "nutrition",
        _RECORDS | _GET | _ROLLUPS,
        "Logged drinks, in millilitres",
    ),
    DataType(
        "food",
        Shape.FOOD,
        "nutrition",
        _LIST | _GET,
        "Foods that can be logged, with energy in kilocalories and nutrients in grams",
        verified=True,
    ),
    DataType(
        "food-measurement-unit",
        Shape.FOOD,
        "nutrition",
        _LIST | _GET,
        "Units that food portions are measured in",
        verified=True,
    ),
    # Write-only, although Google has permissions for reading them
    DataType(
        "menstrual-period",
        Shape.INTERVAL,
        _CYCLE,
        _NOTHING,
        "Logged menstrual periods",
        unavailable=_WRITE_ONLY,
    ),
    DataType(
        "ovulation-test",
        Shape.SAMPLE,
        _CYCLE,
        _NOTHING,
        "Logged ovulation test results",
        unavailable=_WRITE_ONLY,
    ),
    DataType(
        "symptoms",
        Shape.SAMPLE,
        "logged_symptoms",
        _NOTHING,
        "Logged symptoms",
        unavailable=_WRITE_ONLY,
    ),
    DataType(
        "moods",
        Shape.SAMPLE,
        "mindfulness",
        _NOTHING,
        "Logged moods",
        unavailable=_WRITE_ONLY,
    ),
    # Beta
    DataType(
        "running-vertical-oscillation",
        Shape.SAMPLE,
        _ACTIVITY,
        _RECORDS | _ROLLUPS,
        "Up-and-down movement of the body while running, in millimetres",
        channel=Channel.V4BETA,
    ),
    DataType(
        "speed",
        Shape.SAMPLE,
        _ACTIVITY,
        _RECORDS | _ROLLUPS,
        "Speed, in metres per second",
        channel=Channel.V4BETA,
        verified=True,
    ),
    DataType(
        "step-cadence",
        Shape.SAMPLE,
        _ACTIVITY,
        _RECORDS | _ROLLUPS,
        "Steps per minute",
        channel=Channel.V4BETA,
    ),
    DataType(
        "stride-length",
        Shape.SAMPLE,
        _ACTIVITY,
        _RECORDS | _ROLLUPS,
        "Stride length, in metres",
        channel=Channel.V4BETA,
    ),
    DataType(
        "heart-rate-notification",
        Shape.INTERVAL,
        _HEALTH,
        _LIST | _GET,
        "High and low heart rate notifications, in beats per minute",
        channel=Channel.V4BETA,
    ),
    DataType(
        "skin-temperature-sensors",
        Shape.SAMPLE,
        _HEALTH,
        _RECORDS,
        "Skin temperature by sensor, in degrees Celsius",
        channel=Channel.V4BETA,
    ),
    DataType(
        "mindfulness-session",
        Shape.SESSION,
        "mindfulness",
        _RECORDS | _GET | _ROLLUPS,
        "Mindfulness sessions, with heart rate in beats per minute",
        channel=Channel.V4BETA,
    ),
)

BY_ID: dict[str, DataType] = {row.id: row for row in CATALOG}


@dataclass(frozen=True, slots=True)
class ReadMethod:
    """A read method that does not belong to one data type, with every permission it needs."""

    name: str
    scopes: tuple[str, ...]


IDENTITY = ReadMethod("getIdentity", ())
PROFILE = ReadMethod("getProfile", ("profile",))
SETTINGS = ReadMethod("getSettings", ("settings",))
IRN_PROFILE = ReadMethod("getIrnProfile", ("irn",))
PAIRED_DEVICES = ReadMethod("pairedDevices.list", ("settings",))
EXPORT_TCX = ReadMethod("exportExerciseTcx", (_ACTIVITY, "location"))


def find(type_id: str) -> DataType:
    """The row of a data type, or an `InputError` that suggests similar names."""
    row = BY_ID.get(type_id)
    if row is None:
        similar = difflib.get_close_matches(type_id, BY_ID, n=3, cutoff=0.5)
        hint = f" Similar names: {', '.join(similar)}." if similar else ""
        raise InputError(
            f"There is no data type called {shown(type_id)}.{hint} `list_data_types` returns all of them."
        )
    return row


def tools_for(row: DataType) -> list[str]:
    """The tools that serve a data type, for `list_data_types` and for rejection messages."""
    tools = []
    if Op.DAILY_ROLL_UP in row.ops:
        tools.append("get_daily_rollup")
    if Op.ROLL_UP in row.ops:
        tools.append("get_intraday")
    if row.has_records:
        tools.append("get_data_points")
    if row.id == "sleep":
        tools.append("get_sleep")
    if row.id == "exercise":
        tools += ["get_exercises", "get_exercise_route"]
    if row.has_details:
        tools.append("get_record_details")
    return tools


def require_tool(row: DataType, tool: str) -> None:
    """Refuse a data type that a tool cannot serve, naming the tools that can."""
    if row.unavailable is not None:
        raise InputError(f"'{row.id}' cannot be read: {row.unavailable}")
    tools = tools_for(row)
    if tool not in tools:
        raise InputError(f"{tool} does not serve '{row.id}'. Use {' or '.join(tools)} for it.")
