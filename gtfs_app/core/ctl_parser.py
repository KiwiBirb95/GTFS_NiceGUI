from dataclasses import dataclass, field


@dataclass
class TypeBoardFareRow:
    enabled: bool = True
    transit_type: str = ""
    suffix: str = ""
    fare: float = 0.0


@dataclass
class RouteBoardFareRow:
    enabled: bool = True
    route: str = ""
    suffix: str = ""
    fare: float = 0.0


@dataclass
class XferFareRow:
    enabled: bool = True
    kind: str = "INC"  # "INC" | "ABS"
    from_type: str = ""
    from_suffix: str = ""
    to_type: str = ""
    to_suffix: str = ""
    fare: float = 0.0


@dataclass
class ZoneFareRow:
    enabled: bool = True
    suffix: str = ""
    from_zone: int = 1
    to_zone: int = 1
    fare: float = 0.0


@dataclass
class CtlFareStructure:
    vot: float | None = None
    default_board_fare: float | None = None
    type_board_fares: list[TypeBoardFareRow] = field(default_factory=list)
    route_board_fares: list[RouteBoardFareRow] = field(default_factory=list)
    xfer_fares: list[XferFareRow] = field(default_factory=list)
    zone_fares: list[ZoneFareRow] = field(default_factory=list)
    header_comments: list[str] = field(default_factory=list)
    extra_lines: list[str] = field(default_factory=list)
    include_header_comments: bool = True


def _parse_float(raw: str) -> float | None:
    s = raw.strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_int(raw: str) -> int | None:
    s = raw.strip()
    if not s:
        return None
    try:
        return int(s)
    except ValueError:
        return None


def _parse_row_command(line_body: str, enabled: bool, ctl: CtlFareStructure) -> bool:
    """Parse a TypeBoardFare / RouteBoardFare / XferFare* / ZoneFare command line."""
    if "=" not in line_body:
        return False
    key_raw, val_raw = line_body.split("=", 1)
    key = key_raw.strip().lower()
    parts = [p.strip() for p in val_raw.split(",")]

    if key == "typeboardfare":
        if len(parts) != 3:
            return False
        fare = _parse_float(parts[2])
        if fare is None:
            return False
        ctl.type_board_fares.append(
            TypeBoardFareRow(enabled=enabled, transit_type=parts[0], suffix=parts[1], fare=fare)
        )
        return True

    if key == "routeboardfare":
        if len(parts) != 3:
            return False
        fare = _parse_float(parts[2])
        if fare is None:
            return False
        ctl.route_board_fares.append(
            RouteBoardFareRow(enabled=enabled, route=parts[0], suffix=parts[1], fare=fare)
        )
        return True

    if key in ("xferfareinc", "xferfareabs"):
        if len(parts) != 5:
            return False
        fare = _parse_float(parts[4])
        if fare is None:
            return False
        kind = "INC" if key == "xferfareinc" else "ABS"
        ctl.xfer_fares.append(
            XferFareRow(
                enabled=enabled,
                kind=kind,
                from_type=parts[0],
                from_suffix=parts[1],
                to_type=parts[2],
                to_suffix=parts[3],
                fare=fare,
            )
        )
        return True

    if key == "zonefare":
        if len(parts) != 4:
            return False
        from_z = _parse_int(parts[1])
        to_z = _parse_int(parts[2])
        fare = _parse_float(parts[3])
        if from_z is None or to_z is None or fare is None:
            return False
        ctl.zone_fares.append(
            ZoneFareRow(enabled=enabled, suffix=parts[0], from_zone=from_z, to_zone=to_z, fare=fare)
        )
        return True

    return False


def parse_ctl(text: str) -> CtlFareStructure:
    """Parse a STOPS .ctl fare structure file (case-insensitive keys, disabled '!' rows)."""
    ctl = CtlFareStructure()
    in_header = True

    for raw_line in (text or "").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue

        if stripped.startswith("!"):
            body = stripped[1:].lstrip()
            if in_header:
                # Header lines stay header comments unless they are a commented-out valid row command
                probe = CtlFareStructure()
                if _parse_row_command(body, False, probe):
                    in_header = False
                    _parse_row_command(body, False, ctl)
                else:
                    ctl.header_comments.append(stripped)
            else:
                if not _parse_row_command(body, False, ctl):
                    ctl.extra_lines.append(raw_line)
            continue

        in_header = False
        if "=" not in stripped:
            ctl.extra_lines.append(raw_line)
            continue

        key_raw, val_raw = stripped.split("=", 1)
        key = key_raw.strip().lower()
        val = val_raw.strip()

        if key == "vot":
            parsed = _parse_float(val)
            if parsed is not None:
                ctl.vot = parsed
            else:
                ctl.extra_lines.append(raw_line)
        elif key == "defaultboardfare":
            parsed = _parse_float(val)
            if parsed is not None:
                ctl.default_board_fare = parsed
            else:
                ctl.extra_lines.append(raw_line)
        elif not _parse_row_command(stripped, True, ctl):
            ctl.extra_lines.append(raw_line)

    return ctl


def ensure_comment_prefix(line: str) -> str:
    s = line.strip()
    if not s:
        return ""
    return s if s.startswith("!") else f"!{s}"


def serialize_ctl(ctl: CtlFareStructure, *, include_header: bool | None = None) -> str:
    """Serialize a CtlFareStructure to STOPS .ctl text with 2-decimal fares and CRLF endings."""
    emit_header = ctl.include_header_comments if include_header is None else include_header
    sections: list[list[str]] = []

    if emit_header and ctl.header_comments:
        header_lines = []
        for line in ctl.header_comments:
            prefixed = ensure_comment_prefix(line)
            if prefixed:
                header_lines.append(prefixed)
        if header_lines:
            sections.append(header_lines)

    global_lines: list[str] = []
    if ctl.vot is not None:
        global_lines.append(f"VOT={ctl.vot:.2f}")
    if ctl.default_board_fare is not None:
        global_lines.append(f"DefaultBoardFare={ctl.default_board_fare:.2f}")
    if global_lines:
        sections.append(global_lines)

    type_lines = [
        f"{'' if row.enabled else '!'}TypeBoardFare={row.transit_type},{row.suffix},{row.fare:.2f}"
        for row in ctl.type_board_fares
    ]
    if type_lines:
        sections.append(type_lines)

    route_lines = [
        f"{'' if row.enabled else '!'}RouteBoardFare={row.route},{row.suffix},{row.fare:.2f}"
        for row in ctl.route_board_fares
    ]
    if route_lines:
        sections.append(route_lines)

    xfer_lines = [
        (
            f"{'' if row.enabled else '!'}XferFare"
            f"{'ABS' if str(row.kind).upper() == 'ABS' else 'INC'}="
            f"{row.from_type},{row.from_suffix},{row.to_type},{row.to_suffix},{row.fare:.2f}"
        )
        for row in ctl.xfer_fares
    ]
    if xfer_lines:
        sections.append(xfer_lines)

    zone_lines = [
        f"{'' if row.enabled else '!'}ZoneFare={row.suffix},{row.from_zone},{row.to_zone},{row.fare:.2f}"
        for row in ctl.zone_fares
    ]
    if zone_lines:
        sections.append(zone_lines)

    extra_lines = [line.rstrip("\r\n") for line in ctl.extra_lines if line.strip()]
    if extra_lines:
        sections.append(extra_lines)

    if not sections:
        return ""

    lines: list[str] = []
    for idx, section in enumerate(sections):
        if idx > 0:
            lines.append("")
        lines.extend(section)
    return "\r\n".join(lines) + "\r\n"
