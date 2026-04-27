import os
import re
import requests

from datetime import datetime, timedelta
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

load_dotenv()

GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY")

app = FastAPI()


class RouteDurationRequest(BaseModel):
    origin: str
    destination: str
    departure_time: str


class BestDepartureWindowRequest(BaseModel):
    origin: str
    destination: str
    window_start: str
    window_end: str
    interval_minutes: int = Field(default=15, ge=1, le=60)

class RouteNowRequest(BaseModel):
    origin: str
    destination: str


def parse_google_duration(duration: str) -> float:
    """
    Google returns duration like '2532s'.
    This converts it to minutes.
    """
    match = re.match(r"^([\d.]+)s$", duration)

    if not match:
        raise ValueError(f"Unexpected duration format: {duration}")

    seconds = float(match.group(1))
    return round(seconds / 60, 1)


def meters_to_miles(meters: int) -> float:
    return round(meters / 1609.344, 1)


def get_route_estimate(origin: str, destination: str, departure_time: str | None = None) -> dict:
    """
    Calls Google Routes API for a single departure time.
    Returns route duration, static duration, traffic delay, and distance.
    """
    if not GOOGLE_MAPS_API_KEY:
        raise HTTPException(
            status_code=500,
            detail="GOOGLE_MAPS_API_KEY is missing from .env",
        )

    url = "https://routes.googleapis.com/directions/v2:computeRoutes"

    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": GOOGLE_MAPS_API_KEY,
        "X-Goog-FieldMask": "routes.duration,routes.staticDuration,routes.distanceMeters",
    }

    payload = {
        "origin": {"address": origin},
        "destination": {"address": destination},
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE_OPTIMAL",
        "units": "IMPERIAL",
    }

    if departure_time:
        payload["departureTime"] = departure_time

    response = requests.post(url, headers=headers, json=payload)

    if response.status_code != 200:
        raise HTTPException(
            status_code=response.status_code,
            detail=response.json(),
        )

    data = response.json()

    if "routes" not in data or len(data["routes"]) == 0:
        raise HTTPException(
            status_code=404,
            detail="No route found.",
        )

    route = data["routes"][0]

    duration_minutes = parse_google_duration(route["duration"])
    static_duration_minutes = parse_google_duration(route["staticDuration"])
    distance_miles = meters_to_miles(route["distanceMeters"])
    traffic_delay_minutes = max( 0, round(duration_minutes - static_duration_minutes, 1))

    return {
        "origin": origin,
        "destination": destination,
        "departure_time": departure_time,
        "duration_minutes": duration_minutes,
        "static_duration_minutes": static_duration_minutes,
        "traffic_delay_minutes": traffic_delay_minutes,
        "distance_miles": distance_miles,
    }


def parse_iso_datetime(datetime_string: str) -> datetime:
    """
    Converts an ISO datetime string into a Python datetime object.

    Example:
    2026-04-28T07:30:00-05:00
    """
    try:
        return datetime.fromisoformat(datetime_string)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid datetime format: {datetime_string}. Use ISO format like 2026-04-28T07:30:00-05:00",
        )


def generate_departure_times(
    window_start: str,
    window_end: str,
    interval_minutes: int,
) -> list[str]:
    """
    Generates departure times between window_start and window_end.

    Example:
    window_start = 6:30
    window_end = 7:30
    interval = 15

    Returns:
    6:30, 6:45, 7:00, 7:15, 7:30
    """
    start_dt = parse_iso_datetime(window_start)
    end_dt = parse_iso_datetime(window_end)

    if end_dt <= start_dt:
        raise HTTPException(
            status_code=400,
            detail="window_end must be after window_start",
        )

    total_window_minutes = (end_dt - start_dt).total_seconds() / 60

    if total_window_minutes > 180:
        raise HTTPException(
            status_code=400,
            detail="Time window cannot be longer than 3 hours",
        )

    departure_times = []
    current_dt = start_dt

    while current_dt <= end_dt:
        departure_times.append(current_dt.isoformat())
        current_dt += timedelta(minutes=interval_minutes)

    return departure_times


@app.get("/")
def health_check():
    return {"status": "ok"}


@app.post("/route-duration")
def route_duration(request: RouteDurationRequest):
    return get_route_estimate(
        origin=request.origin,
        destination=request.destination,
        departure_time=request.departure_time,
    )


@app.post("/best-departure-window")
def best_departure_window(request: BestDepartureWindowRequest):
    departure_times = generate_departure_times(
        window_start=request.window_start,
        window_end=request.window_end,
        interval_minutes=request.interval_minutes,
    )

    route_options = []

    for departure_time in departure_times:
        estimate = get_route_estimate(
            origin=request.origin,
            destination=request.destination,
            departure_time=departure_time,
        )

        route_options.append(estimate)

    sorted_options = sorted(
        route_options,
        key=lambda option: option["duration_minutes"],
    )

    best_option = sorted_options[0]
    worst_option = sorted_options[-1]

    return {
        "origin": request.origin,
        "destination": request.destination,
        "window_start": request.window_start,
        "window_end": request.window_end,
        "interval_minutes": request.interval_minutes,
        "num_options_checked": len(route_options),
        "best_option": best_option,
        "worst_option": worst_option,
        "all_options": sorted_options,
    }

@app.post("/route-duration-now")
def route_duration_now(request: RouteNowRequest):
    return get_route_estimate(
        origin=request.origin,
        destination=request.destination,
        departure_time=None,
    )