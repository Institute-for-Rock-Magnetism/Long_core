"""Vector calculations and paleomagnetic coordinate transformations."""

from __future__ import annotations

from dataclasses import dataclass
from math import atan2, cos, degrees, isfinite, radians, sin, sqrt
from typing import Any, Mapping

from .models import DomainValidationError, SampleMetadata, VectorMeasurementResult


@dataclass(frozen=True)
class DirectionalVector:
    """A vector and its conventional paleomagnetic direction.

    Coordinates use north/east/down after conversion to geographic space.
    Declination is clockwise from north in [0, 360); inclination is positive
    downward in [-90, 90].  The zero vector has no defined direction, so its
    inclination and declination are ``None``.
    """

    x: float
    y: float
    z: float
    intensity: float
    inclination_deg: float | None
    declination_deg: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "x": self.x,
            "y": self.y,
            "z": self.z,
            "intensity": self.intensity,
            "inclination_deg": self.inclination_deg,
            "declination_deg": self.declination_deg,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "DirectionalVector":
        allowed = {
            "x",
            "y",
            "z",
            "intensity",
            "inclination_deg",
            "declination_deg",
        }
        unknown = sorted(set(data) - allowed)
        missing = sorted(allowed - set(data))
        errors: dict[str, str] = {}
        errors.update({name: "is not a recognized field" for name in unknown})
        errors.update({name: "is required" for name in missing})
        if errors:
            raise DomainValidationError(errors)
        return cls(**dict(data))


@dataclass(frozen=True)
class CoordinateResults:
    specimen: DirectionalVector
    geographic: DirectionalVector | None
    tilt_corrected: DirectionalVector | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "specimen": self.specimen.to_dict(),
            "geographic": self.geographic.to_dict() if self.geographic else None,
            "tilt_corrected": (
                self.tilt_corrected.to_dict() if self.tilt_corrected else None
            ),
        }


def vector_properties(x: float, y: float, z: float) -> DirectionalVector:
    """Calculate intensity, inclination, and declination for one vector."""

    values = {"x": x, "y": y, "z": z}
    errors = {
        name: "must be a finite number"
        for name, value in values.items()
        if isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
    }
    if errors:
        raise DomainValidationError(errors)
    x, y, z = float(x), float(y), float(z)
    horizontal = sqrt(x * x + y * y)
    intensity = sqrt(horizontal * horizontal + z * z)
    if intensity == 0:
        return DirectionalVector(x, y, z, 0.0, None, None)
    inclination = degrees(atan2(z, horizontal))
    declination = degrees(atan2(y, x)) % 360.0
    return DirectionalVector(x, y, z, intensity, inclination, declination)


def specimen_to_geographic(
    result: VectorMeasurementResult,
    azimuth_deg: float,
    plunge_deg: float,
) -> VectorMeasurementResult:
    """Rotate specimen XYZ into north/east/down geographic coordinates.

    ``azimuth_deg`` and ``plunge_deg`` describe the specimen +X axis.  The +Y
    axis is horizontal and 90 degrees clockwise from +X; +Z completes the
    right-handed frame.  This convention is explicit so instrument-specific
    sign or axis mappings can be applied at the adapter boundary.
    """

    _validate_angle("azimuth_deg", azimuth_deg, 0.0, 360.0, upper_inclusive=False)
    _validate_angle("plunge_deg", plunge_deg, -90.0, 90.0, upper_inclusive=True)
    azimuth = radians(azimuth_deg)
    plunge = radians(plunge_deg)
    ca, sa = cos(azimuth), sin(azimuth)
    cp, sp = cos(plunge), sin(plunge)
    north = result.x * cp * ca - result.y * sa - result.z * sp * ca
    east = result.x * cp * sa + result.y * ca - result.z * sp * sa
    down = result.x * sp + result.z * cp
    return VectorMeasurementResult(north, east, down, result.units, result.sample_id)


def geographic_to_tilt(
    result: VectorMeasurementResult,
    bedding_strike_deg: float,
    bedding_dip_deg: float,
) -> VectorMeasurementResult:
    """Untilts a geographic N/E/down vector with a right-hand-rule strike.

    The correction is a right-handed rotation of ``-bedding_dip_deg`` around
    the horizontal strike axis.  Strike is clockwise from north.
    """

    _validate_angle(
        "bedding_strike_deg",
        bedding_strike_deg,
        0.0,
        360.0,
        upper_inclusive=False,
    )
    _validate_angle(
        "bedding_dip_deg", bedding_dip_deg, 0.0, 90.0, upper_inclusive=True
    )
    strike = radians(bedding_strike_deg)
    angle = radians(-bedding_dip_deg)
    axis = (cos(strike), sin(strike), 0.0)
    rotated = _rodrigues((result.x, result.y, result.z), axis, angle)
    return VectorMeasurementResult(*rotated, result.units, result.sample_id)


def calculate_coordinate_results(
    result: VectorMeasurementResult, metadata: SampleMetadata
) -> CoordinateResults:
    """Calculate available specimen, geographic, and tilt-corrected results."""

    specimen = vector_properties(result.x, result.y, result.z)
    if metadata.azimuth_deg is None or metadata.plunge_deg is None:
        return CoordinateResults(specimen, None, None)
    geographic_result = specimen_to_geographic(
        result, metadata.azimuth_deg, metadata.plunge_deg
    )
    geographic = vector_properties(
        geographic_result.x, geographic_result.y, geographic_result.z
    )
    if metadata.bedding_strike_deg is None or metadata.bedding_dip_deg is None:
        return CoordinateResults(specimen, geographic, None)
    tilt_result = geographic_to_tilt(
        geographic_result,
        metadata.bedding_strike_deg,
        metadata.bedding_dip_deg,
    )
    return CoordinateResults(
        specimen,
        geographic,
        vector_properties(tilt_result.x, tilt_result.y, tilt_result.z),
    )


# ---------------------------------------------------------------------------
# LabVIEW Calc/*.vi formulas (Rotate.vi, SPHCAR.vi, IID Calc.vi)
#
# Evidence is the formula-node text in the VI heaps, extracted by zlib-inflating
# Labview_source/Calc/Rotate.vi (heap stream @0x239c) and IID Calc.vi (heap
# stream @0x1508); the OCR copies are reconstructions/calc/Rotate/
# diagram_page1.txt:11-25 (Formation) and :94-106 (Sample) and
# reconstructions/calc/IID_Calc/diagram_page0.txt. Rotate.vi's output is
# north/east/down: at AZ = 90 and DIP = 90 the Sample formula is the identity.
# ---------------------------------------------------------------------------

Vector3 = tuple[float, float, float]


def _finite_args(**values: float) -> None:
    errors = {
        name: "must be a finite number"
        for name, value in values.items()
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value)
    }
    if errors:
        raise DomainValidationError(errors)


def sphcar(lat_deg: float, lon_deg: float) -> Vector3:
    """SPHCAR.vi: unit vector for a latitude/longitude, in degrees.

    ``(cos(lat)cos(lon), cos(lat)sin(lon), sin(lat))``. SPHCAR.vi has no
    formula node; its inputs are ``lat``/``lon`` and its outputs ``X``/``Y``/``Z``
    (SPHCAR.vi heap strings; reconstructions/calc/SPHCAR/front_panel.txt:1-2)
    and the diagram OCR shows two ``COS`` primitives
    (reconstructions/calc/SPHCAR/diagram_page0.txt:5,9). The formula is the
    standard Fortran SPHCAR routine the VI is named after (inferred).
    """

    _finite_args(lat_deg=lat_deg, lon_deg=lon_deg)
    lat, lon = radians(lat_deg), radians(lon_deg)
    return (cos(lat) * cos(lon), cos(lat) * sin(lon), sin(lat))


def rotate_vi_sample(x: float, y: float, z: float, az_deg: float, dip_deg: float) -> Vector3:
    """Rotate.vi "Sample" case, verbatim (formula variables AZ and DIP in degrees).

    From the VI's formula node (Rotate.vi heap @0x239c; OCR
    reconstructions/calc/Rotate/diagram_page1.txt:94-106)::

        Mxr = (Mx * sin(DIP) + Mz * cos(DIP)) * sin(AZ) + My * cos(AZ);
        Myr = -1 * (Mx * sin(DIP) + Mz * cos(DIP)) * cos(AZ) + My * sin(AZ);
        Mzr =  -1 * Mx * cos(DIP) + Mz * sin(DIP);

    ``AZ``/``DIP`` are the formula's own variables after Rotate.vi converts
    degrees to radians ("Radian converesion", constants pi and 180 in the
    VI's default data). Rotate.vi also holds constants 90, 360, 90, 360 that
    condition the operator's Sample Azimuth/Dip before the formula; that
    wiring is not recovered (the block-diagram heap is not decodable with
    pylabview), so this function takes the formula variables directly. Use
    :func:`specimen_to_geographic_labview` for the specimen +X convention.
    """

    _finite_args(x=x, y=y, z=z, az_deg=az_deg, dip_deg=dip_deg)
    az, dip = radians(az_deg), radians(dip_deg)
    tilted = x * sin(dip) + z * cos(dip)
    return (
        tilted * sin(az) + y * cos(az),
        -1 * tilted * cos(az) + y * sin(az),
        -1 * x * cos(dip) + z * sin(dip),
    )


def rotate_vi_formation(vector: Vector3, axis: Vector3, dip_deg: float) -> Vector3:
    """Rotate.vi "Formation" case, verbatim: rotate ``vector`` by ``dip`` about ``axis``.

    From the VI's formula node (Rotate.vi heap @0x239c; OCR
    reconstructions/calc/Rotate/diagram_page1.txt:11-25), with ``e`` the
    SPHCAR.vi axis and ``a`` the input vector::

        nX = (eX*eX*(1-cos(dip)) + cos(dip))*aX + (eX*eY*(1-cos(dip)) - (eZ*sin(dip)))*aY
             + (eX*eZ*(1-cos(dip)) + (eY*sin(dip))*aZ);
        nY = (eY*eX*(1-cos(dip)) + (eZ*sin(dip)))*aX + (eY*eY*(1-cos(dip)) + cos(dip))*aY
             + (eY*eZ*(1-cos(dip)) - (eX*sin(dip))*aZ);
        nZ = (eZ*eX*(1-cos(dip)) - (eY*sin(dip)))*aX + (eZ*eY*(1-cos(dip)) + (eX*sin(dip)))*aY
             + (eZ*eZ*(1-cos(dip)) + cos(dip)*aZ);

    This is the right-handed Rodrigues rotation except for the LabVIEW
    parenthesisation of each third term, which leaves ``eX*eZ*(1-cos)``,
    ``eY*eZ*(1-cos)`` and ``eZ*eZ*(1-cos)`` unmultiplied by ``aZ``. The
    quirk is reproduced; it vanishes for a horizontal axis (``eZ = 0``),
    which is the only axis :func:`geographic_to_tilt_labview` builds.
    """

    ax, ay, az = vector
    ex, ey, ez = axis
    _finite_args(aX=ax, aY=ay, aZ=az, eX=ex, eY=ey, eZ=ez, dip_deg=dip_deg)
    dip = radians(dip_deg)
    c, s, k = cos(dip), sin(dip), 1 - cos(dip)
    return (
        (ex * ex * k + c) * ax + (ex * ey * k - (ez * s)) * ay + (ex * ez * k + (ey * s) * az),
        (ey * ex * k + (ez * s)) * ax + (ey * ey * k + c) * ay + (ey * ez * k - (ex * s) * az),
        (ez * ex * k - (ey * s)) * ax + (ez * ey * k + (ex * s)) * ay + (ez * ez * k + c * az),
    )


def specimen_to_geographic_labview(
    x: float, y: float, z: float, azimuth_deg: float, plunge_deg: float,
) -> Vector3:
    """Specimen XYZ to north/east/down through the Rotate.vi Sample formula.

    ``azimuth_deg``/``plunge_deg`` follow :func:`specimen_to_geographic`: the
    azimuth and downward plunge of the specimen +X axis, +Y horizontal. With
    ``AZ = azimuth + 90`` and ``DIP = plunge + 90`` the Rotate.vi formula is
    exactly that rotation (derived: substituting gives
    ``N = Mx cos p cos a - My sin a - Mz sin p cos a``, and so on). In
    LabVIEW terms DIP is the plunge of the specimen Z axis and AZ - 90 its
    azimuth. Whether LabVIEW's own 90/360 constants implemented this same
    mapping for operator-typed values is not recovered (inferred).
    """

    _validate_angle("azimuth_deg", azimuth_deg, 0.0, 360.0, upper_inclusive=False)
    _validate_angle("plunge_deg", plunge_deg, -90.0, 90.0, upper_inclusive=True)
    return rotate_vi_sample(x, y, z, (azimuth_deg + 90.0) % 360.0, plunge_deg + 90.0)


def geographic_to_tilt_labview(
    north: float, east: float, down: float, bedding_strike_deg: float, bedding_dip_deg: float,
) -> Vector3:
    """Untilt a north/east/down vector through Rotate.vi's Formation case.

    The axis is ``SPHCAR(lat=0, lon=strike + 180)`` and the angle is the
    bedding dip: a right-handed rotation of ``+dip`` about the reversed
    right-hand-rule strike, which equals :func:`geographic_to_tilt`'s
    ``-dip`` about the strike. Rotate.vi feeds SPHCAR a ``lat`` control
    (heap string ``d"lat``) and holds no constant other than 0, 90, 180, 360
    and pi, so a horizontal axis (lat 0) is used (inferred). In LabVIEW terms
    the Formation Azimuth is then the dip direction (strike + 90) and the
    axis longitude Formation Azimuth + 90 (inferred).
    """

    _validate_angle("bedding_strike_deg", bedding_strike_deg, 0.0, 360.0, upper_inclusive=False)
    _validate_angle("bedding_dip_deg", bedding_dip_deg, 0.0, 90.0, upper_inclusive=True)
    axis = sphcar(0.0, (bedding_strike_deg + 180.0) % 360.0)
    return rotate_vi_formation((north, east, down), axis, bedding_dip_deg)


def iid_calc(x: float, y: float, z: float) -> DirectionalVector:
    """IID Calc.vi: intensity, inclination and declination of one vector.

    Formula-node text in IID Calc.vi (heap @0x1508; OCR
    reconstructions/calc/IID_Calc/diagram_page0.txt): intensity
    ``sqrt(Xv^2 + Yv^2 + Zv^2)``, inclination ``arctan(Zv/sqrt(Xv^2 + Yv^2))``,
    declination ``arctan(Yv/Xv)`` in degrees with the quadrant fixed by the
    VI's 180 and 360 constants into [0, 360). That equals
    :func:`vector_properties` (atan2), which this returns. The VI also has an
    "ODP inclination correction" True/False case whose selector is not
    recovered; the standard (positive-down) inclination is returned.
    """

    return vector_properties(x, y, z)


def _validate_angle(
    name: str,
    value: float,
    lower: float,
    upper: float,
    *,
    upper_inclusive: bool,
) -> None:
    valid_number = (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and isfinite(value)
    )
    in_range = valid_number and lower <= value and (
        value <= upper if upper_inclusive else value < upper
    )
    if not in_range:
        bracket = "]" if upper_inclusive else ")"
        raise DomainValidationError({name: f"must be in [{lower}, {upper}{bracket}"})


def _rodrigues(
    vector: tuple[float, float, float],
    axis: tuple[float, float, float],
    angle: float,
) -> tuple[float, float, float]:
    vx, vy, vz = vector
    kx, ky, kz = axis
    cosine, sine = cos(angle), sin(angle)
    dot = kx * vx + ky * vy + kz * vz
    cross = (ky * vz - kz * vy, kz * vx - kx * vz, kx * vy - ky * vx)
    return (
        vx * cosine + cross[0] * sine + kx * dot * (1 - cosine),
        vy * cosine + cross[1] * sine + ky * dot * (1 - cosine),
        vz * cosine + cross[2] * sine + kz * dot * (1 - cosine),
    )

