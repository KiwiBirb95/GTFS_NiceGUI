import io
import zipfile

import pytest

pytest_plugins = ["nicegui.testing.user_plugin"]


def make_zip(files: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buf.getvalue()


@pytest.fixture
def small_feed_zip() -> bytes:
    return make_zip(
        {
            "agency.txt": "agency_id,agency_name\n1,Test Transit\n",
            "routes.txt": "route_id,route_short_name,route_long_name,route_type\nr1,10,Main St,3\n",
            "trips.txt": "route_id,service_id,trip_id,shape_id\nr1,wk,t1,s1\n",
            "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\na,First,34.0,-118.2\nb,Second,34.1,-118.3\n",
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "t1,08:00:00,08:00:00,a,1\nt1,08:10:00,08:10:00,b,2\n"
            ),
            "shapes.txt": (
                "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\ns1,34.0,-118.2,1\ns1,34.1,-118.3,2\n"
            ),
            "calendar.txt": (
                "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                "wk,1,1,1,1,1,0,0,20260105,20260111\n"
            ),
        }
    )
