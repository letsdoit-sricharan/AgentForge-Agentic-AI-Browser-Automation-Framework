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
        
        opened = False
        for i in range(5):
            print(f"Attempt {i} to click search bar...")
            box = await page.locator('div[aria-label*="Search for Movies"]').bounding_box()
            if box:
                await page.mouse.click(box["x"] + 20, box["y"] + 10)
                await page.wait_for_timeout(2000)
                await page.screenshot(path="debug_after_click.png", full_page=True)
                
                inputs = await page.evaluate('''() => {
                    let iframes = Array.from(document.querySelectorAll('iframe')).map(f => f.src);
                    return `Inputs: ${Array.from(document.querySelectorAll('input')).length}, Iframes: ${iframes.join(', ')}`;
                }''')
                print(inputs)
                
                if await page.locator('input[placeholder*="Search"]').is_visible():
                    opened = True
            await page.wait_for_timeout(1000)
            
        if not opened:
            print("Trying dispatchEvent...")
            await page.evaluate('''() => {
                let el = document.querySelector('div[aria-label*="Search for Movies"]');
                if(el) {
                    el.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, view: window}));
                }
            }''')
            await page.wait_for_timeout(2000)
            if await page.locator('input[placeholder*="Search for"]').is_visible():
                print("Modal opened via dispatchEvent!")
            else:
                print("Modal still not open.")
                
        await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
