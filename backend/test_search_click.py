import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        page = await browser.new_page()
        
        await page.goto('https://in.bookmyshow.com/explore/home/mumbai')
        await page.wait_for_timeout(5000)
        
        # Method 1: JS
        print("Trying JS click...")
        await page.evaluate('''() => {
            let btn = document.querySelector('[aria-label*="Search for Movies"]');
            if (btn) btn.click();
        }''')
        await page.wait_for_timeout(1000)
        
        if await page.locator('input[placeholder*="Search for"]').is_visible():
            print("Method 1 succeeded")
        else:
            print("Method 1 failed")
            # Method 2: Playwright Locator
            print("Trying Playwright Locator click...")
            await page.locator('span:has-text("Search for Movies, Events")').first.click(force=True)
            await page.wait_for_timeout(1000)
            if await page.locator('input[placeholder*="Search for"]').is_visible():
                print("Method 2 succeeded")
            else:
                print("Method 2 failed")
                # Method 3: Mouse click
                print("Trying mouse click...")
                box = await page.locator('div[aria-label*="Search for Movies"]').bounding_box()
                if box:
                    await page.mouse.click(box["x"] + box["width"]/2, box["y"] + box["height"]/2)
                    await page.wait_for_timeout(1000)
                    if await page.locator('input[placeholder*="Search for"]').is_visible():
                        print("Method 3 succeeded")
                    else:
                        print("Method 3 failed")
                else:
                    print("Bounding box not found")
        
        await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
