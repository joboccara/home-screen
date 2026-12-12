from datetime import datetime, timedelta
import logging
from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

NUMBER_OF_RAIN_DATA_POINTS = 9
START_TIME_FORMAT =  "%H : %M"
RAIN_LABELS_INTENSITY = {"Pas de pluie": 0, "Pluie faible": 1, "Pluie modérée": 2, "Pluie forte": 3}
INTERVALS_IN_MINUTES = [0, 5, 10, 15, 20, 25, 30, 40, 50]

def scrape_rain_hour(driver):
    try:
        rain_labels = scrape_rain_labels(driver)
        start_time_label = scrape_start_time_label(driver)
        return parse_scraped_data(start_time_label, rain_labels)
    except Exception:
        logging.getLogger("datadog").exception("Rain forecast scraping failed")
        return {"error": True}

def scrape_rain_labels(driver):
    def loaded_labels(driver):
        icons = driver.find_elements(By.CSS_SELECTOR, "#hour-rain .hour-rain-segment-icon")
        if len(icons) != NUMBER_OF_RAIN_DATA_POINTS:
            return False
        labels = [icon.get_attribute("alt") for icon in icons]
        return labels if all(labels) else False

    return WebDriverWait(driver, 20, ignored_exceptions=(StaleElementReferenceException,)).until(
        loaded_labels, "The nine-point rain forecast did not load")

def scrape_start_time_label(driver):
    return driver.find_element(By.CSS_SELECTOR, "#hour-rain .hour-rain-times span").text

def parse_scraped_data(start_time_label, rain_labels):
    if len(rain_labels) != NUMBER_OF_RAIN_DATA_POINTS:
        raise ValueError(f"Expected {NUMBER_OF_RAIN_DATA_POINTS} rain forecast points")
    result = {}
    rain_intensities = parse_rain_labels(rain_labels)
    try:
        start_time = datetime.strptime(start_time_label, "%Hh%M")
    except ValueError:
        start_time = datetime.strptime(start_time_label, START_TIME_FORMAT)
    for index, interval_in_minutes in enumerate(INTERVALS_IN_MINUTES):
        time = start_time + timedelta(minutes=interval_in_minutes)
        result[time] = rain_intensities[index]
    return result

def parse_rain_labels(rain_labels):
    if (any(label not in RAIN_LABELS_INTENSITY for label in rain_labels)):
        raise Exception("Unknown rain label")
    return [RAIN_LABELS_INTENSITY.get(rain_label) for rain_label in rain_labels]
