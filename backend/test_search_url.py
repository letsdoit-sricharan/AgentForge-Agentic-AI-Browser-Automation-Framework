import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context()
        page = await context.new_page()
        
        await page.goto('https://in.bookmyshow.com', timeout=60000)
        await page.locator('input[placeholder="Search for your city"]').wait_for(timeout=15000)
        await page.locator('input[placeholder="Search for your city"]').fill("Mumbai")
        await page.locator('li:has-text("Mumbai")').first.click(force=True)
        await page.wait_for_timeout(5000)
        
        print("Navigating to search page directly...")
        await page.goto("https://in.bookmyshow.com/search?q=Odyssey", timeout=30000)
        await page.wait_for_timeout(5000)
        
        print(f"URL: {page.url}")
        print(f"Title: {await page.title()}")
        
        await page.screenshot(path="debug_search_url.png", full_page=True)
        print("Saved debug_search_url.png")
        
        # Check for search results
        body_text = await page.evaluate('() => document.body.innerText.substring(0, 2000)')
        print("Body text:")
        print(body_text)
        
        await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
