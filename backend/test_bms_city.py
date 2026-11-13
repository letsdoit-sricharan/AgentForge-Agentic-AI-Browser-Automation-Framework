import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.goto("https://in.bookmyshow.com", wait_until="load")
        
        try:
            print("Page loaded. Looking for popup...")
            search_box = page.locator('input[placeholder="Search for your city"]')
            try:
                await search_box.wait_for(timeout=3000, state="visible")
                print("Popup was already visible.")
            except:
                print("Clicking header to open popup...")
                header_btn = page.locator("#common-header-region")
                await header_btn.click(force=True)
                await search_box.wait_for(timeout=5000, state="visible")
                print("Popup is now visible.")
            
            # Click Mumbai
            print("Clicking MUMBAI...")
            mumbai_icon = page.locator('img[alt="MUMBAI"]').first
            if await mumbai_icon.is_visible():
                await mumbai_icon.click(force=True)
                print("Clicked MUMBAI icon.")
            else:
                print("MUMBAI icon not visible. Filling search box...")
                await search_box.fill("Mumbai")
                await page.wait_for_timeout(1000)
                city_loc = page.locator('span:text-is("Mumbai")').first
                await city_loc.click(force=True)
                print("Clicked Mumbai span.")
                
            await page.wait_for_timeout(3000)
            
            header_region = page.locator("#common-header-region")
            if await header_region.is_visible():
                text = await header_region.inner_text()
                print("Header text:", repr(text))
            else:
                print("Header region not found!")
                
        except Exception as e:
            print("Error:", e)
        finally:
            await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
