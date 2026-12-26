"""Open the local console via a short-lived ticket, without putting the API key in a URL."""
import webbrowser

from dotenv import dotenv_values
import requests

from create_service_env import path

if __name__ == "__main__":
    config = dotenv_values(path, interpolate=False)
    address = "http://127.0.0.1:" + str(int(config["PAPER_HTTP_PORT"]))
    with requests.Session() as client:
        client.trust_env = False
        response = client.post(address + "/api/access", headers={
            "Authorization": "Bearer " + config["PAPER_API_TOKEN"]}, allow_redirects=False, timeout=8)
        response.raise_for_status()
        webbrowser.open(address + "/#ticket=" + response.json()["ticket"])
