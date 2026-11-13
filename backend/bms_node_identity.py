import asyncio
from playwright.async_api import async_playwright

async def run_test():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context()
        page = await context.new_page()
        
        print("1. Loading homepage...")
        await page.goto("https://in.bookmyshow.com/")
        
        print("2. Selecting city Mumbai...")
        await page.locator("img[alt='MUMBAI']").click()
        
        print("3. Storing initial node reference in window object...")
        await page.wait_for_selector('div[aria-label*="Search for Movies"]', state="attached")
        initial_info = await page.evaluate('''() => {
            const el = document.querySelector('div[aria-label*="Search for Movies"]');
            window.__initialSearchBtn = el;
            const rect = el.getBoundingClientRect();
            return {
                isConnected: el.isConnected,
                outerHTML: el.outerHTML,
                ariaLabel: el.getAttribute('aria-label'),
                rect: rect
            };
        }''')
        
        print(f"INITIAL INFO: {initial_info}")
        
        print("4. Waiting for overlay to disappear (simulating WaitClickableAction)...")
        for _ in range(30):
            try:
                intercepted = await page.evaluate('''() => {
                    const el = document.querySelector('div[aria-label*="Search for Movies"]');
                    const rect = el.getBoundingClientRect();
                    const topEl = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
                    if (!topEl) return false;
                    return !(el === topEl || el.contains(topEl));
                }''')
                if not intercepted:
                    print("Overlay disappeared!")
                    break
            except Exception:
                pass
            await asyncio.sleep(0.5)
            
        print("5. Checking node identity after wait...")
        final_info = await page.evaluate('''() => {
            const el = document.querySelector('div[aria-label*="Search for Movies"]');
            const isSameNode = (el === window.__initialSearchBtn);
            const initialStillConnected = window.__initialSearchBtn ? window.__initialSearchBtn.isConnected : false;
            const rect = el.getBoundingClientRect();
            return {
                isSameNode: isSameNode,
                initialStillConnected: initialStillConnected,
                isConnected: el.isConnected,
                outerHTML: el.outerHTML,
                ariaLabel: el.getAttribute('aria-label'),
                rect: rect
            };
        }''')
        
        print(f"FINAL INFO: {final_info}")
        
        print("6. Testing standard Playwright click on the CURRENT node...")
        try:
            await page.locator('div[aria-label*="Search for Movies"]').first.click(timeout=3000)
            await asyncio.sleep(2)
            if await page.locator('input[placeholder*="Search for"]').is_visible(timeout=2000):
                print("SUCCESS: Click worked!")
            else:
                print("FAILED: Click executed but modal did not open.")
        except Exception as e:
            print(f"ERROR: {e}")
            
        await browser.close()

if __name__ == "__main__":
    asyncio.run(run_test())
