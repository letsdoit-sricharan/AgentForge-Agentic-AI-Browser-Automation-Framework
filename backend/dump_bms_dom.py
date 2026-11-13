import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.goto("https://in.bookmyshow.com", wait_until="networkidle")
        
        try:
            html = await page.evaluate("() => document.body.innerHTML")
            with open("bms_dump.html", "w", encoding="utf-8") as f:
                f.write(html)
            print("Dumped DOM.")
        except Exception as e:
            print("Error:", e)
        finally:
            await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
