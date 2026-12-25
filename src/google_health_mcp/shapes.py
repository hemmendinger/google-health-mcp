"""Which API fields become which keys, for every data type and for the account resources.

The keys carry their unit (`distance_m`, `kcal`, `bpm`). Every field of Google's schema is either written by
one of the parts below or named in a `Dropped` part with the reason; a test checks that against
`schema_snapshot.json`. The parts themselves are explained in `shaping.py`.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from .catalog import DataType, Shape
from .shaping import (
    TEXT_LIMIT,
    Amounts,
    Derived,
    Dropped,
    Group,
    Interval,
    Json,
    Moment,
    Notes,
    Part,
    Rows,
    Stretch,
    Text,
    Value,
    Values,
    View,
    calendar_day,
    code,
    dig,
    divided_by,
    enum,
    flag,
    last_segment,
    milliseconds,
    minutes,
    number,
    utc_offset,
    utc_time,
    whole,
    write_parts,
)
from .times import parse_instant

_TO_METRES = divided_by(1000)
_TO_KILOGRAMS = divided_by(1000)
_TO_CENTIMETRES = divided_by(10)

_INTERVAL: tuple[Part, ...] = (
    Interval(),
    Dropped("repeats start and end without the offset", ("interval.civilStartTime", "interval.civilEndTime")),
)
_SAMPLE: tuple[Part, ...] = (
    Moment(),
    Dropped("repeats the time without the offset", ("sampleTime.civilTime",)),
)
_DAY: tuple[Part, ...] = (Value("date", "date", calendar_day),)

_DISPLAY_UNIT = "the unit a value was typed in; the value itself is converted already"
_BOOKKEEPING = "when Google stored this piece of the record"

_MEDICAL_DEVICE = Group(
    "medicalDeviceInfo",
    "device",
    (
        Text("deviceModel", "model"),
        Text("firmwareVersion", "firmware_version"),
        Text("algorithmVersion", "algorithm_version"),
        Text("serviceVersion", "service_version"),
        Text("featureVersion", "feature_version"),
    ),
    full_only=True,
)


def _metrics(path: str) -> tuple[Part, ...]:
    """The totals of a workout or of one of its splits."""
    return (
        Value(f"{path}.distanceMillimeters", "distance_m", _TO_METRES),
        Value(f"{path}.caloriesKcal", "kcal", number),
        Value(f"{path}.averageHeartRateBeatsPerMinute", "avg_bpm", whole),
        Value(f"{path}.steps", "steps", whole),
        Value(f"{path}.activeZoneMinutes", "active_zone_minutes", whole),
        Value(f"{path}.elevationGainMillimeters", "elevation_gain_m", _TO_METRES),
        Value(f"{path}.averageSpeedMillimetersPerSecond", "avg_speed_m_per_s", _TO_METRES, full_only=True),
        Value(f"{path}.averagePaceSecondsPerMeter", "avg_pace_s_per_km", _per_kilometre, full_only=True),
        Value(f"{path}.runVo2Max", "run_vo2_max", number, full_only=True),
        Value(f"{path}.totalSwimLengths", "swim_lengths", number, full_only=True),
        Group(
            f"{path}.heartRateZoneDurations",
            "zone_min",
            (
                Value("lightTime", "LIGHT", minutes),
                Value("moderateTime", "MODERATE", minutes),
                Value("vigorousTime", "VIGOROUS", minutes),
                Value("peakTime", "PEAK", minutes),
            ),
            full_only=True,
        ),
        Group(
            f"{path}.mobilityMetrics",
            "running_form",
            (
                Value("avgCadenceStepsPerMinute", "cadence_steps_per_min", number),
                Value("avgGroundContactTimeDuration", "ground_contact_ms", milliseconds),
                Value("avgStrideLengthMillimeters", "stride_length_m", _TO_METRES),
                Value("avgVerticalOscillationMillimeters", "vertical_oscillation_mm", whole),
                Value("avgVerticalRatio", "vertical_ratio_pct", number),
            ),
            full_only=True,
        ),
    )


def _per_kilometre(value: Any) -> float | int | None:
    return number(float(value) * 1000)


def _splits(path: str, key: str) -> Rows:
    return Rows(
        path,
        key,
        (
            Interval(""),
            Value("splitType", "split_type", enum),
            Value("activeDuration", "active_min", minutes),
            *_metrics("metricsSummary"),
        ),
        full_only=True,
    )


def _sleep_pieces(path: str, key: str) -> Rows:
    return Rows(
        path,
        key,
        (Stretch(), Value("type", "stage", enum), Dropped(_BOOKKEEPING, ("createTime", "updateTime"))),
        full_only=True,
    )


def _efficiency(row: Json) -> int | None:
    asleep, period = row.get("minutes_asleep"), row.get("minutes_in_sleep_period")
    return round(100 * asleep / period) if asleep is not None and period else None


def _unless_zero(value: Any) -> int | None:
    """Google writes 0 for nights that a device detected, because nobody said when the lights went out."""
    return whole(value) or None


def _wake_date(row: Json) -> str | None:
    end = row.get("end")
    return None if end is None else str(end)[:10]


def _all_zone_minutes(row: Json) -> int | None:
    found = [row.get(key) for key in ("fat_burn_azm", "cardio_azm", "peak_azm")]
    known = [value for value in found if value is not None]
    return sum(known) if known else None


def _food_amounts(energy: str, weight: str) -> tuple[Part, ...]:
    """Energy and macronutrients, which logs and rollups name differently."""
    return (
        Value(f"energy.{energy}", "kcal", number, zero=True),
        Value(f"energyFromFat.{energy}", "fat_kcal", number, zero=True),
        Value(f"totalFat.{weight}", "fat_g", number, zero=True),
        Value(f"totalCarbohydrate.{weight}", "carbs_g", number, zero=True),
        Amounts("nutrients", "nutrients_g", "nutrient", f"quantity.{weight}", number),
    )


def _serving(*, plural: bool) -> tuple[Part, ...]:
    common: tuple[Part, ...] = (
        Value("amount", "amount", number),
        Text("foodMeasurementUnitDisplayName", "unit"),
        Value("foodMeasurementUnit", "unit_id", last_segment),
    )
    if not plural:
        return common
    return (
        *common,
        Value("multiplier", "multiplier", number),
        Text("foodMeasurementUnitDisplayNamePlural", "unit_plural"),
    )


@dataclass(frozen=True, slots=True)
class AlertWindows(Part):
    """The windows an irregular rhythm notification is based on, with their heartbeats.

    The full view lists the heartbeats of all windows together, because `get_record_details` returns a long
    list in slices and can only do that with one list. The windows overlap, so a heartbeat names all windows
    it is part of instead of being listed once for each.
    """

    def paths(self) -> Iterator[str]:
        for name in ("startTime", "startUtcOffset", "endTime", "endUtcOffset", "positive"):
            yield f"alertWindows[].{name}"
        for name in ("physicalTime", "utcOffset", "beatsPerMinute"):
            yield f"alertWindows[].heartBeats[].{name}"

    def keys(self) -> Iterator[str]:
        yield from ("alert_windows", "heart_beats")

    def write(self, source: Json, row: Json, view: View) -> None:
        windows: list[Json] = []
        beats: dict[datetime, Json] = {}
        for position, window in enumerate(source.get("alertWindows") or [], start=1):
            shaped: Json = {"window": position}
            Interval("").write(window, shaped, view)
            Value("positive", "positive", flag, zero=True).write(window, shaped, view)
            window_beats = window.get("heartBeats") or []
            if not view.full:
                shaped["heart_beat_count"] = len(window_beats)
            windows.append(shaped)
            for beat in window_beats:
                time = view.local(beat["physicalTime"], beat.get("utcOffset"))
                bpm = whole(beat.get("beatsPerMinute") or 0)
                entry = {"windows": [], "time": time, "bpm": bpm}
                beats.setdefault(parse_instant(beat["physicalTime"]), entry)["windows"].append(position)
        row["alert_windows"] = windows
        if view.full:
            row["heart_beats"] = [beats[instant] for instant in sorted(beats)]


@dataclass(frozen=True, slots=True)
class TypeShape:
    """How the records and the rollups of one data type are written."""

    record: tuple[Part, ...] = ()
    rollup: tuple[Part, ...] = ()


def _average_range(field: str, key: str) -> tuple[Part, ...]:
    return tuple(Value(f"{field}{end}", f"{end.lower()}_{key}", number) for end in ("Avg", "Min", "Max"))


SHAPES: dict[str, TypeShape] = {
    # Activity and fitness
    "steps": TypeShape(
        record=(*_INTERVAL, Value("count", "steps", whole, zero=True)),
        rollup=(Value("countSum", "steps", whole, zero=True),),
    ),
    "distance": TypeShape(
        record=(*_INTERVAL, Value("millimeters", "distance_m", _TO_METRES, zero=True)),
        rollup=(Value("millimetersSum", "distance_m", _TO_METRES, zero=True),),
    ),
    "active-energy-burned": TypeShape(
        record=(*_INTERVAL, Value("kcal", "active_kcal", number, zero=True)),
        rollup=(Value("kcalSum", "active_kcal", number, zero=True),),
    ),
    "active-zone-minutes": TypeShape(
        record=(
            *_INTERVAL,
            Value("heartRateZone", "zone", enum),
            Value("activeZoneMinutes", "active_zone_minutes", whole, zero=True),
        ),
        rollup=(
            # Not named minutes: one minute in cardio or peak earns two.
            Value("sumInFatBurnHeartZone", "fat_burn_azm", whole, zero=True),
            Value("sumInCardioHeartZone", "cardio_azm", whole, zero=True),
            Value("sumInPeakHeartZone", "peak_azm", whole, zero=True),
            Derived("active_zone_minutes", _all_zone_minutes),
        ),
    ),
    "time-in-heart-rate-zone": TypeShape(
        record=(*_INTERVAL, Value("heartRateZoneType", "zone", enum)),
        rollup=(
            Amounts("timeInHeartRateZones", "zone_min", "heartRateZone", "duration", minutes, zero="0s"),
        ),
    ),
    "sedentary-period": TypeShape(
        record=_INTERVAL,
        rollup=(Value("durationSum", "sedentary_min", minutes),),
    ),
    "altitude": TypeShape(
        record=(*_INTERVAL, Value("gainMillimeters", "altitude_gain_m", _TO_METRES, zero=True)),
        rollup=(Value("gainMillimetersSum", "altitude_gain_m", _TO_METRES, zero=True),),
    ),
    "swim-lengths-data": TypeShape(
        record=(
            *_INTERVAL,
            Value("swimStrokeType", "stroke_type", enum),
            Value("strokeCount", "strokes", whole, zero=True),
        ),
        rollup=(Value("strokeCountSum", "strokes", whole, zero=True),),
    ),
    "active-minutes": TypeShape(
        record=(
            *_INTERVAL,
            Amounts("activeMinutesByActivityLevel", "active_min", "activityLevel", "activeMinutes", whole),
        ),
        rollup=(
            Amounts(
                "activeMinutesRollupByActivityLevel", "active_min", "activityLevel", "activeMinutesSum", whole
            ),
        ),
    ),
    "floors": TypeShape(
        record=(*_INTERVAL, Value("count", "floors", whole, zero=True)),
        rollup=(Value("countSum", "floors", whole, zero=True),),
    ),
    "total-calories": TypeShape(rollup=(Value("kcalSum", "total_kcal", number, zero=True),)),
    "calories-in-heart-rate-zone": TypeShape(
        rollup=(Amounts("caloriesInHeartRateZones", "zone_kcal", "heartRateZone", "kcal", number),),
    ),
    "activity-level": TypeShape(record=(*_INTERVAL, Value("activityLevelType", "level", enum))),
    "basal-energy-burned": TypeShape(record=(*_INTERVAL, Value("kcal", "basal_kcal", number, zero=True))),
    "exercise": TypeShape(
        record=(
            *_INTERVAL,
            Value("exerciseType", "exercise_type", enum),
            Text("displayName", "name"),
            Value("activeDuration", "active_min", minutes),
            *_metrics("metricsSummary"),
            Value("exerciseMetadata.hasGps", "has_gps", flag, zero=True),
            Value("exerciseMetadata.poolLengthMillimeters", "pool_length_m", _TO_METRES, full_only=True),
            Notes(),
            _splits("splits", "splits"),
            _splits("splitSummaries", "laps"),
            Rows(
                "exerciseEvents",
                "events",
                (
                    Moment("", "eventTime", "eventUtcOffset"),
                    Value("exerciseEventType", "event", enum),
                ),
                full_only=True,
            ),
            Value("createTime", "created", utc_time, full_only=True),
            Value("updateTime", "updated", utc_time, full_only=True),
        ),
    ),
    "daily-vo2-max": TypeShape(
        record=(
            *_DAY,
            Value("vo2Max", "vo2_max", number),
            Value("cardioFitnessLevel", "cardio_fitness_level", enum),
            Value("estimated", "estimated", flag),
            Value("vo2MaxCovariance", "vo2_max_covariance", number),
        ),
    ),
    "vo2-max": TypeShape(
        record=(*_SAMPLE, Value("vo2Max", "vo2_max", number), Value("measurementMethod", "method", enum)),
    ),
    "run-vo2-max": TypeShape(
        record=(*_SAMPLE, Value("runVo2Max", "run_vo2_max", number)),
        rollup=_average_range("rate", "run_vo2_max"),
    ),
    # Health metrics and measurements
    "heart-rate": TypeShape(
        record=(
            *_SAMPLE,
            Value("beatsPerMinute", "bpm", whole),
            Value("metadata.motionContext", "motion", enum),
            Value("metadata.sensorLocation", "sensor_location", enum),
        ),
        rollup=_average_range("beatsPerMinute", "bpm"),
    ),
    "core-body-temperature": TypeShape(
        record=(
            *_SAMPLE,
            Value("temperatureCelsius", "temp_c", number),
            Value("measurementLocation", "location", enum),
            Dropped("an identifier; the row carries the record's own id", ("id",)),
        ),
        rollup=_average_range("temperatureCelsius", "temp_c"),
    ),
    "weight": TypeShape(
        record=(*_SAMPLE, Value("weightGrams", "weight_kg", _TO_KILOGRAMS), Notes()),
        rollup=(Value("weightGramsAvg", "avg_weight_kg", _TO_KILOGRAMS),),
    ),
    "body-fat": TypeShape(
        record=(*_SAMPLE, Value("percentage", "body_fat_pct", number)),
        rollup=(Value("bodyFatPercentageAvg", "avg_body_fat_pct", number),),
    ),
    "blood-glucose": TypeShape(
        record=(
            *_SAMPLE,
            Value("bloodGlucoseMilligramsPerDeciliter", "glucose_mg_per_dl", number),
            Value("measurementTiming", "timing", enum),
            Value("mealType", "meal", enum),
            Value("specimen", "specimen", enum),
            Value("measurementSource", "measured_by", enum),
            Notes(),
        ),
        rollup=(Value("bloodGlucoseMilligramsPerDeciliterAvg", "avg_glucose_mg_per_dl", number),),
    ),
    "height": TypeShape(record=(*_SAMPLE, Value("heightMillimeters", "height_cm", _TO_CENTIMETRES))),
    "heart-rate-variability": TypeShape(
        record=(
            *_SAMPLE,
            Value("rootMeanSquareOfSuccessiveDifferencesMilliseconds", "hrv_rmssd_ms", number),
            Value("standardDeviationMilliseconds", "hrv_sd_ms", number),
            Value("metadata.lowFrequencyPower", "low_frequency_power", number),
            Value("metadata.highFrequencyPower", "high_frequency_power", number),
        ),
    ),
    "oxygen-saturation": TypeShape(record=(*_SAMPLE, Value("percentage", "spo2_pct", number))),
    "respiratory-rate-sleep-summary": TypeShape(
        record=(
            *_SAMPLE,
            *(
                Group(
                    f"{stage}SleepStats",
                    f"{stage}_sleep",
                    (
                        Value("breathsPerMinute", "breaths_per_min", number),
                        Value("standardDeviation", "sd", number),
                        Value("signalToNoise", "signal_to_noise", number),
                    ),
                )
                for stage in ("full", "light", "deep", "rem")
            ),
        ),
    ),
    "daily-resting-heart-rate": TypeShape(
        record=(
            *_DAY,
            Value("beatsPerMinute", "resting_hr_bpm", whole),
            Value("dailyRestingHeartRateMetadata.calculationMethod", "method", enum),
        ),
    ),
    "daily-heart-rate-variability": TypeShape(
        record=(
            *_DAY,
            Value("averageHeartRateVariabilityMilliseconds", "hrv_ms", number),
            Value(
                "deepSleepRootMeanSquareOfSuccessiveDifferencesMilliseconds",
                "deep_sleep_hrv_rmssd_ms",
                number,
            ),
            Value("nonRemHeartRateBeatsPerMinute", "non_rem_hr_bpm", whole),
            Value("entropy", "entropy", number),
        ),
    ),
    "daily-oxygen-saturation": TypeShape(
        record=(
            *_DAY,
            Value("averagePercentage", "spo2_pct", number),
            Value("lowerBoundPercentage", "spo2_ci_low_pct", number),
            Value("upperBoundPercentage", "spo2_ci_high_pct", number),
            Value("standardDeviationPercentage", "spo2_sd_30d_pct", number),
        ),
    ),
    "daily-respiratory-rate": TypeShape(record=(*_DAY, Value("breathsPerMinute", "breaths_per_min", number))),
    "daily-sleep-temperature-derivations": TypeShape(
        record=(
            *_DAY,
            Value("nightlyTemperatureCelsius", "nightly_temp_c", number),
            Value("baselineTemperatureCelsius", "baseline_temp_c", number),
            Value("relativeNightlyStddev30dCelsius", "relative_sd_30d_c", number),
        ),
    ),
    "daily-heart-rate-zones": TypeShape(
        record=(
            *_DAY,
            Rows(
                "heartRateZones",
                "zones",
                (
                    Value("heartRateZoneType", "zone", enum),
                    Value("minBeatsPerMinute", "min_bpm", whole, zero=True),
                    Value("maxBeatsPerMinute", "max_bpm", whole),
                ),
            ),
        ),
    ),
    # Sleep
    "sleep": TypeShape(
        record=(
            *_INTERVAL,
            Derived("wake_date", _wake_date),
            # Google writes zeros out here, so a missing figure is one it does not have (yet).
            Value("summary.minutesAsleep", "minutes_asleep", whole),
            Value("summary.minutesAwake", "minutes_awake", whole),
            Value("summary.minutesInSleepPeriod", "minutes_in_sleep_period", whole),
            Derived("efficiency_pct", _efficiency),
            Amounts("summary.stagesSummary", "stage_min", "type", "minutes", whole),
            Value("metadata.mainSleep", "main_sleep", flag),
            Value("metadata.nap", "nap", flag),
            Value("metadata.processed", "processed", flag, zero=True),
            Value("metadata.stagesStatus", "stages_status", enum),
            Value("type", "sleep_type", enum, full_only=True),
            Value("metadata.manuallyEdited", "manually_edited", flag, full_only=True),
            Value("summary.minutesToFallAsleep", "minutes_to_fall_asleep", _unless_zero, full_only=True),
            Value("summary.minutesAfterWakeUp", "minutes_after_wake_up", _unless_zero, full_only=True),
            Rows(
                "summary.stagesSummary",
                "stage_counts",
                (Value("type", "stage", enum), Value("count", "times", whole, zero=True)),
                full_only=True,
            ),
            _sleep_pieces("stages", "stages"),
            _sleep_pieces("shortAwakenings", "short_awakenings"),
            Rows("outOfBedSegments", "out_of_bed", (Stretch(),), full_only=True),
            Value("createTime", "created", utc_time, full_only=True),
            Value("updateTime", "updated", utc_time, full_only=True),
            Dropped("an identifier from the data source", ("metadata.externalId",)),
        ),
    ),
    # ECG and irregular rhythm notifications
    "electrocardiogram": TypeShape(
        record=(
            # Google documents that start and end are equal, and that older readings have no offset or 0.
            Interval(with_end=False, zero_is_unknown=True),
            Dropped(
                "repeats the start without the offset", ("interval.civilStartTime", "interval.civilEndTime")
            ),
            Value("resultClassification", "classification", enum),
            Value("beatsPerMinuteAvg", "avg_bpm", whole),
            Value("leadNumber", "lead_number", whole, full_only=True),
            Value("samplingFrequencyHertz", "sampling_hz", whole),
            Value("millivoltsScalingFactor", "waveform_units_per_mv", whole, full_only=True),
            _MEDICAL_DEVICE,
            Values("waveformSamples", "waveform", whole, count_key="waveform_sample_count"),
        ),
    ),
    "irregular-rhythm-notification": TypeShape(
        record=(
            *_INTERVAL,
            _MEDICAL_DEVICE,
            AlertWindows(),
            Dropped(
                "repeat other times of the record without the offset",
                (
                    "alertWindows[].civilStartTime",
                    "alertWindows[].civilEndTime",
                    "alertWindows[].heartBeats[].civilTime",
                ),
            ),
        ),
    ),
    # Nutrition
    "nutrition-log": TypeShape(
        record=(
            *_INTERVAL,
            Text("foodDisplayName", "food"),
            Value("food", "food_id", last_segment),
            Value("mealType", "meal", enum),
            Group("serving", "serving", _serving(plural=False)),
            *_food_amounts("kcal", "grams"),
            Dropped(
                _DISPLAY_UNIT,
                (
                    "energy.userProvidedUnit",
                    "energyFromFat.userProvidedUnit",
                    "totalFat.userProvidedUnit",
                    "totalCarbohydrate.userProvidedUnit",
                    "nutrients[].quantity.userProvidedUnit",
                ),
            ),
        ),
        rollup=(
            *_food_amounts("kcalSum", "gramsSum"),
            Dropped(
                _DISPLAY_UNIT,
                (
                    "energy.userProvidedUnitLast",
                    "energyFromFat.userProvidedUnitLast",
                    "totalFat.userProvidedUnitLast",
                    "totalCarbohydrate.userProvidedUnitLast",
                    "nutrients[].quantity.userProvidedUnitLast",
                ),
            ),
        ),
    ),
    "hydration-log": TypeShape(
        record=(
            *_INTERVAL,
            Value("amountConsumed.milliliters", "volume_ml", number, zero=True),
            Dropped(_DISPLAY_UNIT, ("amountConsumed.userProvidedUnit",)),
        ),
        rollup=(
            Value("amountConsumed.millilitersSum", "volume_ml", number, zero=True),
            Dropped(_DISPLAY_UNIT, ("amountConsumed.userProvidedUnitLast",)),
        ),
    ),
    "food": TypeShape(
        record=(
            Text("displayName", "name"),
            Text("brand", "brand"),
            Text("description", "description", TEXT_LIMIT),
            Value("mealType", "meal", enum),
            Value("energyAvg.kcal", "avg_kcal", number, zero=True),
            Value("energyMin.kcal", "min_kcal", number, zero=True),
            Value("energyMax.kcal", "max_kcal", number, zero=True),
            Value("energyFromFat.kcal", "fat_kcal", number, zero=True),
            Value("totalFat.grams", "fat_g", number, zero=True),
            Value("totalCarbohydrate.grams", "carbs_g", number, zero=True),
            Amounts("nutrients", "nutrients_g", "nutrient", "quantity.grams", number),
            Group("defaultServing", "default_serving", _serving(plural=True)),
            Rows("servings", "servings", _serving(plural=True), count_key="serving_count"),
            Value("accessLevel", "access_level", enum, full_only=True),
            Value("languageCode", "language", code, full_only=True),
            Dropped(
                _DISPLAY_UNIT,
                (
                    "energyAvg.userProvidedUnit",
                    "energyMin.userProvidedUnit",
                    "energyMax.userProvidedUnit",
                    "energyFromFat.userProvidedUnit",
                    "totalFat.userProvidedUnit",
                    "totalCarbohydrate.userProvidedUnit",
                    "nutrients[].quantity.userProvidedUnit",
                ),
            ),
        ),
    ),
    "food-measurement-unit": TypeShape(
        record=(Text("displayName", "name"), Text("pluralDisplayName", "plural_name")),
    ),
    # Write-only
    "menstrual-period": TypeShape(),
    "ovulation-test": TypeShape(),
    "symptoms": TypeShape(),
    "moods": TypeShape(),
    # Beta
    "running-vertical-oscillation": TypeShape(
        record=(*_SAMPLE, Value("millimeters", "vertical_oscillation_mm", number)),
        rollup=(Value("millimetersAvg", "avg_vertical_oscillation_mm", number),),
    ),
    "speed": TypeShape(
        record=(*_SAMPLE, Value("millimetersPerSecond", "speed_m_per_s", _TO_METRES, zero=True)),
        rollup=(Value("millimetersPerSecondAvg", "avg_speed_m_per_s", _TO_METRES),),
    ),
    "step-cadence": TypeShape(
        record=(*_SAMPLE, Value("stepsPerMinute", "steps_per_min", whole, zero=True)),
        rollup=(Value("stepsPerMinuteAvg", "avg_steps_per_min", number),),
    ),
    "stride-length": TypeShape(
        record=(*_SAMPLE, Value("millimeters", "stride_length_m", _TO_METRES)),
        rollup=(Value("millimetersAvg", "avg_stride_length_m", _TO_METRES),),
    ),
    "heart-rate-notification": TypeShape(
        record=(
            *_INTERVAL,
            Value("notificationType", "notification_type", enum),
            Value("thresholdBeatsPerMinute", "threshold_bpm", whole),
            Value("triggerValueBeatsPerMinute", "trigger_bpm", whole),
        ),
    ),
    "skin-temperature-sensors": TypeShape(
        record=(
            *_SAMPLE,
            Rows(
                "sensorData",
                "sensors",
                (
                    Value("temperatureCelsius", "temp_c", number),
                    Value("metadata.sensorType", "sensor_type", enum),
                    Value("metadata.measurementLocation", "location", enum),
                    Value("metadata.measurementState", "state", enum),
                ),
            ),
        ),
    ),
    "mindfulness-session": TypeShape(
        record=(
            *_INTERVAL,
            Group(
                "heartRateSummary",
                "heart_rate",
                (
                    Value("startBeatsPerMinute", "start_bpm", whole),
                    Value("averageBeatsPerMinute", "avg_bpm", whole),
                    Value("endBeatsPerMinute", "end_bpm", whole),
                ),
                needs="health_metrics_and_measurements",
            ),
            Rows("pauseIntervals", "pauses", (Stretch(has_offsets=False),), count_key="pause_count"),
        ),
        rollup=(Value("sessionCount", "sessions", whole, zero=True),),
    ),
}

#: Where a record came from. Only rows of `get_data_points(raw=True)` carry it.
SOURCE: tuple[Part, ...] = (
    Text("application.packageName", "app"),
    Text("device.displayName", "device"),
    Text("device.manufacturer", "manufacturer"),
    Value("device.formFactor", "form_factor", enum),
    Value("platform", "platform", enum),
    Value("recordingMethod", "recording_method", enum),
    Dropped("client ids", ("application.googleWebClientId", "application.webClientId")),
)

_STRIDES_NEED = "activity_and_fitness"

#: The account resources, by the name of their schema.
ACCOUNT_SHAPES: dict[str, tuple[Part, ...]] = {
    "Profile": (
        Value("age", "age", whole),
        Value("membershipStartDate", "member_since", calendar_day),
        Value("userConfiguredWalkingStrideLengthMm", "walking_stride_set_m", _TO_METRES, needs=_STRIDES_NEED),
        Value("userConfiguredRunningStrideLengthMm", "running_stride_set_m", _TO_METRES, needs=_STRIDES_NEED),
        Value("autoWalkingStrideLengthMm", "walking_stride_auto_m", _TO_METRES, needs=_STRIDES_NEED),
        Value("autoRunningStrideLengthMm", "running_stride_auto_m", _TO_METRES, needs=_STRIDES_NEED),
        Dropped("holds the user id", ("name",)),
    ),
    "Settings": (
        Value("timeZone", "timezone", code),
        Value("utcOffset", "utc_offset", utc_offset),
        Value("languageLocale", "locale", code),
        Value("foodLanguageCode", "food_language", code),
        Value("distanceUnit", "distance_unit", enum),
        Value("heightUnit", "height_unit", enum),
        Value("weightUnit", "weight_unit", enum),
        Value("temperatureUnit", "temperature_unit", enum),
        Value("waterUnit", "water_unit", enum),
        Value("swimUnit", "swim_unit", enum),
        Value("glucoseUnit", "glucose_unit", enum),
        Value("autoStrideEnabled", "auto_stride", flag),
        Value("strideLengthWalkingType", "walking_stride_type", enum),
        Value("strideLengthRunningType", "running_stride_type", enum),
        Dropped("holds the user id", ("name",)),
    ),
    "IrnProfile": (
        Value("onboardingStatus", "onboarded", flag, zero=True),
        Value("enrollmentStatus", "enrolled", flag, zero=True),
        Value("updateTime", "last_analyzable_sync", utc_time),
        Dropped("holds the user id", ("name",)),
    ),
    "PairedDevice": (
        Text("deviceVersion", "product"),
        Value("deviceType", "device_type", enum),
        Value("batteryStatus", "battery", code),
        Value("batteryLevel", "battery_level", whole),
        Value("lastSyncTime", "last_sync", utc_time),
        Values("features", "features", code),
        Dropped("identifiers that no tool accepts", ("name", "macAddress")),
    ),
}

#: The one long list of a record that `get_record_details` returns in slices.
SLICED_KEYS = {"electrocardiogram": "waveform", "irregular-rhythm-notification": "heart_beats"}


def record_id(record: Json) -> str | None:
    """The id of a record. Reconciled and raw records keep their name under different keys."""
    name = record.get("dataPointName") or record.get("name")
    return last_segment(name) if name else None


def record_row(data_type: DataType, record: Json, view: View) -> Json:
    """One record of `list`, `reconcile` or `get` as a row."""
    row: Json = {}
    if data_type.has_details:
        identifier = record_id(record)
        if identifier:
            row["id"] = identifier
    row |= write_parts(SHAPES[data_type.id].record, record.get(data_type.response_key) or {}, view)
    if view.source:
        row["source"] = write_parts(SOURCE, record.get("dataSource") or {}, view)
    return row


def rollup_row(data_type: DataType, point: Json | None, view: View) -> Json:
    """The value of one rollup window as a row, all null when Google has no data for the window."""
    parts: Sequence[Part] = SHAPES[data_type.id].rollup
    value = None if point is None else point.get(data_type.response_key)
    if value is None:
        return dict.fromkeys(itertools.chain.from_iterable(part.keys() for part in parts))
    return write_parts(parts, value, view)


def record_time(data_type: DataType, record: Json) -> datetime | date | None:
    """When a record is, for sorting: the end of a sleep session, else its start, sample time or date."""
    value = record.get(data_type.response_key) or {}
    if data_type.shape is Shape.DAILY:
        day = value.get("date")
        return None if day is None else date.fromisoformat(calendar_day(day))
    if data_type.shape is Shape.SAMPLE:
        instant = dig(value, "sampleTime.physicalTime")
    elif data_type.id == "sleep":
        instant = dig(value, "interval.endTime")
    else:
        instant = dig(value, "interval.startTime")
    return None if instant is None else parse_instant(instant)


def text_fields(data_type: DataType) -> list[str]:
    """The keys of a type that can hold text written by a person or another app."""

    def found(parts: Sequence[Part]) -> Iterator[str]:
        for part in parts:
            if isinstance(part, Text):
                yield part.key
            elif isinstance(part, Notes):
                yield "notes"
            elif isinstance(part, Group | Rows):
                yield from found(part.parts)

    shape = SHAPES[data_type.id]
    return list(dict.fromkeys(found((*shape.record, *shape.rollup))))
