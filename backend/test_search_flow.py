import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context()
        page = await context.new_page()
        
        # 1. Open homepage
        print("Navigating to homepage...")
        await page.goto('https://in.bookmyshow.com', timeout=60000)
        
        # 2. Select city
        print("Selecting city Mumbai...")
        # Wait for search input in popup
        await page.locator('input[placeholder="Search for your city"]').wait_for(timeout=15000)
        await page.locator('input[placeholder="Search for your city"]').fill("Mumbai")
        # Click the first li result
        await page.locator('li:has-text("Mumbai")').first.click(force=True)
        
        # 3. Wait for redirect to /explore/home/mumbai
        print("Waiting for page load...")
        await page.wait_for_timeout(5000)
        
        # 4. Take screenshot of homepage
        await page.screenshot(path="debug_after_city.png", full_page=True)
        print("Saved debug_after_city.png")
        
        # 5. Try clicking Search Bar
        print("Attempting to click Search Bar using Playwright...")
        try:
            search_btn = page.locator('div[aria-label*="Search for Movies"]').first
            await search_btn.click(force=True, timeout=5000)
            print("Click success!")
        except Exception as e:
            print(f"Click failed: {e}")
            
        await page.wait_for_timeout(2000)
        
        # Check if modal opened
        try:
            input_visible = await page.locator('input[placeholder*="Search for"]').is_visible(timeout=3000)
            if input_visible:
                print("Modal OPENED! Input found.")
                await page.screenshot(path="debug_modal_opened.png", full_page=True)
                print("Saved debug_modal_opened.png")
                
                # Try filling it
                await page.locator('input[placeholder*="Search for"]').fill("Odyssey")
                print("Filled search box with 'Odyssey'")
                
                await page.wait_for_timeout(3000)
                
                # Evaluate the JS extraction!
                results = await page.evaluate('''() => {
                    let input = document.querySelector('input[placeholder*="Search for"]');
                    let modal = input ? input.closest('div[role="dialog"]') : document.body;
                    if (!modal) modal = document.body;
                    
                    let items = Array.from(modal.querySelectorAll('a, li, [role="option"]'));
                    let results = items.map(item => item.innerText || item.textContent).filter(text => text && text.trim().length > 2);
                    return [...new Set(results)];
                }''')
                print(f"JS Extraction Results: {results}")
                
            else:
                print("Modal did NOT open (input not visible).")
        except Exception as e:
            print(f"Error checking modal: {e}")
        
        await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
