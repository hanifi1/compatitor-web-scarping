import time
import os
import requests
import pandas as pd
from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from webdriver_manager.chrome import ChromeDriverManager

import json

# Constants
CATEGORY_URLS = [
    "https://www.lacoste.com/ca/en/lacoste/men/clothing/polos/",
    "https://www.lacoste.com/ca/en/lacoste/women/clothing/polos/",
    # "https://www.lacoste.com/ca/en/lacoste/kids/clothing/polos/" # Redirects or 404s
]


PHOTOS_DIR = "photos"
OUTPUT_FILE = "products.xlsx"

def setup_driver():
    """Initializes and returns a Chrome Selenium driver."""
    options = Options()
    options.add_argument("--headless")  # Run in headless mode (optional)
    options.add_argument("--start-maximized")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("user-agent=Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
    
    driver = webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=options)
    return driver

def scroll_to_bottom(driver):
    """Scrolls down and clicks 'Show more' until all products are loaded."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    
    while True:
        # Scroll to bottom to trigger any lazy loading or visibility
        driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
        time.sleep(2)
        
        try:
            # Look for the "Show more" button
            # Selector based on the HTML found: a.js-plp-next-btn
            load_more_btn = WebDriverWait(driver, 5).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "a.js-plp-next-btn"))
            )
            
            # Scroll into view
            driver.execute_script("arguments[0].scrollIntoView(true);", load_more_btn)
            time.sleep(1)
            
            if load_more_btn.is_displayed():
                print("Found 'Show more' button. Clicking...")
                driver.execute_script("arguments[0].click();", load_more_btn)
                time.sleep(5) # Wait for products to load
            else:
                print("'Show more' button found but not visible. Stopping.")
                break
                
        except Exception:
            print("No more 'Show more' buttons found.")
            break

def download_image_with_selenium(driver, url, filepath):
    """Downloads an image using Selenium's context to avoid 403 errors."""
    try:
        script = """
            var url = arguments[0];
            var callback = arguments[1];
            fetch(url).then(response => {
                if (!response.ok) throw new Error('Network response was not ok');
                return response.blob();
            }).then(blob => {
                var reader = new FileReader();
                reader.readAsDataURL(blob);
                reader.onloadend = function() {
                    callback(reader.result);
                }
            }).catch(error => callback('ERROR: ' + error.message));
        """
        result = driver.execute_async_script(script, url)
        if result and result.startswith("data:"):
            # Result is "data:image/jpeg;base64,..."
            header, encoded = result.split(",", 1)
            import base64
            data = base64.b64decode(encoded)
            with open(filepath, "wb") as f:
                f.write(data)
            return True
        elif result and result.startswith("ERROR:"):
            print(f"JS Error downloading {url}: {result}")
    except Exception as e:
        print(f"Failed to download image with Selenium: {e}")
    return False

def extract_product_with_llm(html_content):
    """Uses local Ollama LLM to extract product details from HTML."""
    prompt = f"""
    You are a helpful assistant that extracts product data from HTML.
    Extract the following fields from the provided HTML snippet:
    - Name (product name)
    - Price (current price)
    - Discount (if any, e.g., "-30%")
    - Product URL (href)
    - Image URL (src or srcset)

    HTML Snippet:
    {html_content}

    Return ONLY a JSON object with keys: "Name", "Price", "Discount", "Product URL", "Image URL".
    Do not include markdown formatting or explanations.
    """
    
    try:
        response = requests.post(
            "http://localhost:11434/api/generate",
            json={
                "model": "mistral:latest",
                "prompt": prompt,
                "stream": False,
                "format": "json"
            },
            timeout=30
        )
        if response.status_code == 200:
            return response.json().get("response", "{}")
        else:
            print(f"LLM Error: {response.status_code} - {response.text}")
            return None
    except Exception as e:
        print(f"LLM Exception: {e}")
        return None

def main():
    # Create photos directory if it doesn't exist
    if not os.path.exists(PHOTOS_DIR):
        os.makedirs(PHOTOS_DIR)

    driver = setup_driver()
    all_products = []
    
    try:
        for category_url in CATEGORY_URLS:
            print(f"Navigating to {category_url}...")
            driver.get(category_url)
            time.sleep(5)  # Initial wait
            
            print("Scrolling to load all products...")
            scroll_to_bottom(driver)
            
            print("Parsing page content...")
            soup = BeautifulSoup(driver.page_source, "html.parser")
            
            product_tiles = soup.select("div.product-tile")
            print(f"Found {len(product_tiles)} products in this category.")
            
            for i, tile in enumerate(product_tiles):
                try:
                    product_data = {}
                    
                    # 1. Try Standard Extraction (BS4) first - Fast
                    # Name
                    name_elem = tile.select_one("h2.js-product-tile-title")
                    product_data["Name"] = name_elem.get_text(strip=True) if name_elem else "N/A"
                    
                    # Price
                    price_elem = tile.select_one(".sales-price")
                    product_data["Price"] = price_elem.get_text(strip=True) if price_elem else "N/A"
                    
                    # Discount
                    discount_elem = tile.select_one(".item-flag")
                    product_data["Discount"] = discount_elem.get_text(strip=True) if discount_elem else "N/A"

                    # Product URL
                    link_elem = tile.select_one("a.js-product-tile-link")
                    if link_elem:
                        product_url = link_elem.get("href")
                        if product_url and not product_url.startswith("http"):
                            product_url = "https://www.lacoste.com" + product_url
                        product_data["Product URL"] = product_url
                    else:
                        product_data["Product URL"] = "N/A"

                    # Image URL
                    img_url = None
                    picture_elem = tile.select_one("div.js-product-tile-image-wrapper picture")
                    if picture_elem:
                        sources = picture_elem.select("source")
                        for source in sources:
                            srcset = source.get("srcset")
                            if srcset:
                                candidates = srcset.split(",")
                                best_candidate = candidates[-1].strip().split(" ")[0]
                                if "imwidth=" in best_candidate:
                                    img_url = best_candidate
                                    break
                        if not img_url:
                            img_elem = picture_elem.select_one("img")
                            if img_elem:
                                img_url = img_elem.get("src")
                    if img_url and img_url.startswith("//"):
                        img_url = "https:" + img_url
                    product_data["Image URL"] = img_url

                    # 2. Fallback to LLM if critical data is missing - Robust
                    if product_data["Name"] == "N/A" or product_data["Price"] == "N/A":
                        print(f"Standard extraction failed for product {i}. Trying LLM...")
                        llm_result_json = extract_product_with_llm(str(tile))
                        if llm_result_json:
                            try:
                                llm_data = json.loads(llm_result_json)
                                # Update only missing fields
                                if product_data["Name"] == "N/A": product_data["Name"] = llm_data.get("Name", "N/A")
                                if product_data["Price"] == "N/A": product_data["Price"] = llm_data.get("Price", "N/A")
                                if product_data["Discount"] == "N/A": product_data["Discount"] = llm_data.get("Discount", "N/A")
                                if product_data["Product URL"] == "N/A": product_data["Product URL"] = llm_data.get("Product URL", "N/A")
                                if not product_data["Image URL"]: product_data["Image URL"] = llm_data.get("Image URL")
                            except json.JSONDecodeError:
                                print("Failed to parse LLM JSON response.")

                    # Download Image
                    img_url = product_data.get("Image URL")
                    img_filename = ""
                    if img_url:
                        global_index = len(all_products) + 1
                        img_filename = f"product_{global_index}.jpg"
                        img_path = os.path.join(PHOTOS_DIR, img_filename)
                        if not download_image_with_selenium(driver, img_url, img_path):
                             print(f"Failed to download image for product {global_index}")
                    
                    product_data["Image Filename"] = img_filename
                    all_products.append(product_data)
                    print(f"Extracted: {product_data.get('Name')}")
                    
                except Exception as e:
                    print(f"Error extracting product {i}: {e}")
                    continue

        # Save to Excel
        if all_products:
            df = pd.DataFrame(all_products)
            df.to_excel(OUTPUT_FILE, index=False)
            print(f"Saved {len(all_products)} products to {OUTPUT_FILE}")
        else:
            print("No products found.")
        
    except Exception as e:
        print(f"An error occurred: {e}")
    finally:
        driver.quit()

if __name__ == "__main__":
    main()
