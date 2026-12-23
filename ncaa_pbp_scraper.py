
"""
Agrest Analytics - NCAA Single Game Play-by-Play Scraper
Test game: 6626579

Downloads the rendered NCAA play-by-play page,
saves the original HTML, and exports all table rows
to a CSV for inspection.
"""

import os
import json
import time
import pandas as pd

from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.chrome.service import Service
from selenium.common.exceptions import TimeoutException


# ============================================================
# SETTINGS
# ============================================================

GAME_ID = "6636461"

BASE_URL = "https://stats.ncaa.org/contests/{}/play_by_play"

OUTPUT_DIR = "ncaa_pbp_test"

os.makedirs(OUTPUT_DIR, exist_ok=True)

HTML_PATH = os.path.join(OUTPUT_DIR, f"{GAME_ID}_raw.html")
CSV_PATH = os.path.join(OUTPUT_DIR, f"{GAME_ID}_plays.csv")


# ============================================================
# DOWNLOAD GAME PAGE
# ============================================================



def download_game():

    print(f"Starting NCAA scraper for game {GAME_ID}...")

    options = webdriver.ChromeOptions()

    # Launch a new Chrome browser
    options.add_argument("--start-maximized")

    service = Service(
        r"C:\Users\Josh Agrest\Desktop\agrest_analytics\drivers\chromedriver.exe"
    )

    driver = webdriver.Chrome(service=service, options=options)

    try:
        url = BASE_URL.format(GAME_ID)

        print(f"Opening: {url}")

        driver.get(url)

        # Wait for play-by-play tables to load
        try:
            WebDriverWait(driver, 45).until(
                lambda d: d.execute_script(
                    "return document.querySelectorAll('table tr').length"
                ) > 0
            )

        except TimeoutException:
            print("\nTimed out waiting for the play-by-play table.")
            print("Page title:", driver.title)
            print("Current URL:", driver.current_url)

            print("\nPage text:")
            print(driver.execute_script(
                "return document.body ? document.body.innerText : 'No body found'"
            )[:3000])

            with open("6626579_debug.html", "w", encoding="utf-8") as f:
                f.write(driver.page_source)

            driver.save_screenshot("6626579_debug.png")

            raise RuntimeError(
                "Could not find play-by-play tables."
            )

        html = driver.page_source

        if "Access Denied" in html or "errors.edgesuite.net" in html:
            raise RuntimeError(
                "NCAA blocked the request. No game data was downloaded."
            )

        with open(HTML_PATH, "w", encoding="utf-8") as file:
            file.write(html)

        print("\nSuccessfully downloaded NCAA page.")
        print(f"Raw HTML saved: {HTML_PATH}")
        print(f"HTML length: {len(html):,} characters")

        return html

    finally:
        driver.quit()




# ============================================================
# EXTRACT PLAY-BY-PLAY TABLES
# ============================================================

def extract_plays(html):

    soup = BeautifulSoup(html, "html.parser")

    tables = soup.find_all("table")

    print(f"Found {len(tables)} HTML tables.")

    plays = []

    for table_number, table in enumerate(tables, start=1):

        # Look for the closest preceding period heading
        period_heading = None

        for previous in table.find_all_previous(
            ["h1", "h2", "h3", "h4", "div"]
        ):

            classes = previous.get("class", [])

            text = previous.get_text(" ", strip=True)

            if (
                "card-header" in classes
                or any(
                    word in text.lower()
                    for word in ["period", "half", "overtime", "quarter"]
                )
            ):
                if text:
                    period_heading = text
                    break

        rows = table.find_all("tr")

        for row_number, row in enumerate(rows, start=1):

            cells = row.find_all(["td", "th"])

            if not cells:
                continue

            cell_values = [
                cell.get_text(" ", strip=True)
                for cell in cells
            ]

            # Ignore completely empty rows
            if not any(cell_values):
                continue

            play = {
                "game_id": GAME_ID,
                "table_number": table_number,
                "period_heading": period_heading,
                "row_number": row_number,
                "cell_count": len(cell_values),
                "row_text": " | ".join(cell_values),
                "raw_cells_json": json.dumps(cell_values),
            }

            # Preserve individual cells without assuming
            # every NCAA game uses the same table structure.
            for i, value in enumerate(cell_values, start=1):
                play[f"cell_{i}"] = value

            plays.append(play)

    return plays


# ============================================================
# SAVE CSV
# ============================================================

def save_results(plays):

    if not plays:
        print("ERROR: No play-by-play rows were extracted.")
        print("Check the saved HTML file.")
        return

    df = pd.DataFrame(plays)

    df.to_csv(CSV_PATH, index=False, encoding="utf-8-sig")

    print("\n" + "=" * 50)
    print("SCRAPER COMPLETE")
    print("=" * 50)

    print(f"Game ID: {GAME_ID}")
    print(f"Tables extracted: {df['table_number'].nunique()}")
    print(f"Rows extracted: {len(df)}")
    print(f"CSV saved: {CSV_PATH}")

# ============================================================
# MAIN
# ============================================================

if __name__ == "__main__":

    html = download_game()

    plays = extract_plays(html)

    save_results(plays)
