import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        page = await browser.new_page()
        
        await page.goto('https://in.bookmyshow.com/explore/home/mumbai')
        await page.wait_for_timeout(10000)
        
        await page.screenshot(path="debug_homepage.png", full_page=True)
        print("Saved debug_homepage.png")
        
        await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
