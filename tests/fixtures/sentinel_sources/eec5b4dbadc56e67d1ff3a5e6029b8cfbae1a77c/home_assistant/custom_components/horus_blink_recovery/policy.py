"""Pure, deterministic recovery policy; time values are monotonic seconds."""
from dataclasses import dataclass

ERRORS = ("connection refused", "invalid data found when processing input",
          "stream ended; no additional packets")
PREFIX = "homeassistant.components.stream.stream."
CAMERAS = {
    "camera.cellar_doors_cellar_doors_live": "camera.back_of_the_house_cellar_doors",
    "camera.side_of_the_house_side_of_house_2": "camera.side_of_the_house_side_of_house",
    "camera.driveway_driveway_1_live": "camera.driveway_driveway_1",
    "camera.driveway_driveway_2_live": "camera.driveway_driveway_2",
    "camera.back_of_house_back_door_live": "camera.back_of_the_house_back_door",
    "camera.front_of_house_front_door_bell_live": "camera.front_of_house_front_door_bell",
    "camera.back_of_house_back_of_house": "camera.back_of_the_house_back_of_house",
    "camera.front_of_house_front_of_house_live": "camera.front_of_house_front_of_house",
}
WINDOW = 120
DELAY = 10
COOLDOWN = 300

def matching_camera(logger, message):
    if not logger.startswith(PREFIX):
        return None
    camera = logger[len(PREFIX):]
    return camera if camera in CAMERAS and any(x in message.lower() for x in ERRORS) else None

@dataclass
class Incident:
    first: float
    last: float
    refreshed: float | None = None
    attempted: bool = False
    last_report: float = 0.0
    cooldown_reported: bool = False

class Policy:
    def __init__(self):
        self.incidents = {}
    def recovered(self, camera):
        self.incidents.pop(camera, None)
    def error(self, camera, now):
        item = self.incidents.get(camera)
        if item is None or now - item.last > WINDOW:
            self.incidents[camera] = Incident(now, now)
            return None
        item.last = now
        if item.attempted:
            return None
        if item.refreshed is None:
            if now - item.first >= DELAY:
                item.refreshed = now
                return "refresh"
        elif now - item.refreshed >= DELAY:
            return "reload"
        return None
