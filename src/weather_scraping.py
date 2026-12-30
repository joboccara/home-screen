import cairosvg
from io import BytesIO
from PIL import Image, ImageOps
import requests
from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

PERIOD_TRANSLATIONS = {
    "Matin": "Morning",
    "Après-midi": "Aftern.",
    "Soirée": "Evening"
}

WEEK_DAYS_TRANSLATIONS = {
    "LUNDI": "Mon",
    "MARDI": "Tue",
    "MERCREDI": "Wed",
    "JEUDI": "Thu",
    "VENDREDI": "Fri",
    "SAMEDI": "Sat",
    "DIMANCHE": "Sun"
}

def scrape_weather(driver):
    wait = WebDriverWait(driver, 20, ignored_exceptions=(StaleElementReferenceException,))
    wait.until(lambda d: len(d.find_elements(By.CLASS_NAME, "mf-day-carousel__card")) >= 3,
               "The three-day weather forecast did not load")
    days_weather = []
    for day_index in range(3):
        card = driver.find_elements(By.CLASS_NAME, "mf-day-carousel__card")[day_index]
        day_in_month = card.find_element(By.CLASS_NAME, "mf-day-carousel__dom").get_attribute("textContent").strip()
        if card.get_attribute("aria-pressed") != "true":
            # The fixed mobile header can cover these controls in headless Chrome.
            driver.execute_script("arguments[0].click();", card)

        # The switch is only available for today and tomorrow. Select today
        # first so this also works when a previous scrape left a later day open.
        if day_index == 0:
            toggle = wait.until(lambda d: d.find_element(By.CLASS_NAME, "mf-jh-switch__label--jours"))
            if toggle.get_attribute("aria-checked") != "true":
                driver.execute_script("arguments[0].click();", toggle)

        panel = wait.until(lambda d: _selected_day_panel(d, day_index, day_in_month),
                           "The selected day's daily weather forecast did not load")
        days_weather.extend(parse_days_weather([panel]))
    return days_weather


def _selected_day_panel(driver, day_index, day_in_month):
    cards = driver.find_elements(By.CLASS_NAME, "mf-day-carousel__card")
    if len(cards) <= day_index or cards[day_index].get_attribute("aria-pressed") != "true":
        return False
    panel = driver.find_element(By.CLASS_NAME, "mf-atmogramme-panel--jours")
    date_parts = panel.find_element(By.CLASS_NAME, "mf-hero__date").text.split()
    # Selection and forecast rendering can finish at different times.
    # The carousel pads single-digit days ("01"), while the header shows "1".
    if len(date_parts) < 2 or date_parts[1].lstrip("0") != day_in_month.lstrip("0"):
        return False
    return panel if _periods_lis_from_day_li(panel) else False

def parse_days_weather(day_panels):
    days_weather = []
    for panel in day_panels:
        periods_weather = [
            _period_weather_from_li(period)
            for period in _periods_lis_from_day_li(panel)
            if period.find_element(By.CLASS_NAME, "mf-moments-row__label").text in PERIOD_TRANSLATIONS
        ]
        if periods_weather:
            days_weather.append({
                "day_name": translate_day_name(panel.find_element(By.CLASS_NAME, "mf-hero__date").text),
                "periods_weather": periods_weather,
            })
    return days_weather

def _periods_lis_from_day_li(day_li):
    return day_li.find_elements(By.CLASS_NAME, "mf-moments-row__item")

def _period_weather_from_li(period_li):
    original_period = period_li.find_element(By.CLASS_NAME, "mf-moments-row__label").text
    temperature = period_li.find_element(By.CLASS_NAME, "mf-moments-row__temp").text
    image_url = period_li.find_element(By.CLASS_NAME, "mf-moments-row__icon").get_attribute("src")
    image_svg = requests.get(image_url).content
    image_png = cairosvg.svg2png(bytestring=image_svg)
    image = ImageOps.invert(Image.open(BytesIO(image_png)).convert("RGB"))
    return {"period": _translate_period(original_period), "image": image, "temperature": temperature}

def translate_day_name(day_name):
    week_day, day_in_month = day_name.split()[:2]
    translated_week_day = WEEK_DAYS_TRANSLATIONS.get(week_day.upper(), week_day)
    return f"{translated_week_day} {day_in_month}"


def _translate_period(period):
    if period in PERIOD_TRANSLATIONS.keys():
        return PERIOD_TRANSLATIONS[period]
    else:
        return period
