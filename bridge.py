"""Philips Hue Bridge discovery, pairing, and light control."""

import json
import time
import requests
import yaml


def load_config(path="config.yaml"):
    with open(path) as f:
        return yaml.safe_load(f)


def save_config(config, path="config.yaml"):
    with open(path, "w") as f:
        yaml.dump(config, f, default_flow_style=False)


def create_user(bridge_ip):
    """Create a new API user on the bridge. Requires button press first."""
    url = f"http://{bridge_ip}/api"
    payload = {"devicetype": "hue-music-viz#pc"}

    print("Press the button on your Hue Bridge, then press Enter...")
    input()

    resp = requests.post(url, json=payload, timeout=5)
    data = resp.json()

    if isinstance(data, list) and "success" in data[0]:
        username = data[0]["success"]["username"]
        print(f"Created API user: {username}")
        return username
    else:
        error = data[0].get("error", {}).get("description", "Unknown error")
        raise RuntimeError(f"Failed to create user: {error}")


def get_entertainment_area(bridge_ip, username, area_name):
    """Find an Entertainment Area by name and return its group ID and light IDs."""
    url = f"http://{bridge_ip}/api/{username}/groups"
    resp = requests.get(url, timeout=5)
    groups = resp.json()

    for group_id, group in groups.items():
        if group.get("type") == "Entertainment" and group.get("name") == area_name:
            light_ids = group.get("lights", [])
            print(f"Found Entertainment Area '{area_name}' (group {group_id})")
            print(f"  Light IDs: {light_ids}")
            return group_id, light_ids

    available = [
        f"  '{g['name']}' (type={g['type']})"
        for g in groups.values()
    ]
    raise RuntimeError(
        f"Entertainment Area '{area_name}' not found. Available groups:\n"
        + "\n".join(available)
    )


def get_light_details(bridge_ip, username, light_ids):
    """Get name and capabilities of each light."""
    url = f"http://{bridge_ip}/api/{username}/lights"
    resp = requests.get(url, timeout=5)
    lights = resp.json()

    details = {}
    for lid in light_ids:
        light = lights.get(str(lid), {})
        details[str(lid)] = {
            "name": light.get("name", f"Light {lid}"),
            "type": light.get("type", "Unknown"),
            "modelid": light.get("modelid", ""),
        }
        print(f"  Light {lid}: {details[str(lid)]['name']} ({details[str(lid)]['type']})")

    return details


def set_light_color(bridge_ip, username, light_id, hue, sat, bri, transition_time=1):
    """Set a light's color using the REST API.

    Args:
        hue: 0-65535
        sat: 0-254
        bri: 1-254
        transition_time: in multiples of 100ms (1 = 100ms)
    """
    url = f"http://{bridge_ip}/api/{username}/lights/{light_id}/state"
    payload = {
        "on": True,
        "hue": int(hue),
        "sat": int(sat),
        "bri": max(1, int(bri)),
        "transitiontime": transition_time,
    }
    try:
        requests.put(url, json=payload, timeout=1)
    except requests.RequestException:
        pass  # don't crash on transient network issues


def discover_and_setup():
    """Interactive setup: create API user, find entertainment area, map lights."""
    config = load_config()
    bridge_ip = config["bridge"]["ip"]

    # Step 1: Create API user if needed
    if not config["bridge"]["username"]:
        username = create_user(bridge_ip)
        config["bridge"]["username"] = username
        save_config(config)
    else:
        username = config["bridge"]["username"]
        print(f"Using existing API user: {username}")

    # Step 2: Find entertainment area
    area_name = config["entertainment_area"]
    group_id, light_ids = get_entertainment_area(bridge_ip, username, area_name)

    # Step 3: Get light details
    print("\nLights in Entertainment Area:")
    details = get_light_details(bridge_ip, username, light_ids)

    # Step 4: Auto-assign lights to bands if not configured
    bands = ["bass", "low_mid", "mid", "high_mid", "treble"]
    mapping = config.get("mapping", {})
    needs_save = False

    for i, band in enumerate(bands):
        if not mapping.get(band) and i < len(light_ids):
            mapping[band] = str(light_ids[i])
            needs_save = True

    if needs_save:
        config["mapping"] = mapping
        save_config(config)
        print("\nAuto-assigned light mapping:")
        for band, lid in mapping.items():
            name = details.get(str(lid), {}).get("name", f"Light {lid}")
            print(f"  {band}: {name} (ID {lid})")

    return config, details


if __name__ == "__main__":
    print("=== Hue Music Visualizer — Bridge Setup ===\n")
    config, lights = discover_and_setup()
    print("\nSetup complete! Config saved to config.yaml")
