import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        # UserAgent mimicking a real browser to bypass basic anti-bot which might hide the popup
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/114.0.0.0 Safari/537.36"
        )
        page = await context.new_page()
        await page.goto("https://in.bookmyshow.com", wait_until="load")
        
        try:
            print("Page loaded. Looking for popup...")
            search_box = page.locator('input[placeholder="Search for your city"]')
            try:
                await search_box.wait_for(timeout=5000, state="visible")
                print("Popup was already visible.")
            except:
                print("Popup not visible. Taking screenshot...")
                await page.screenshot(path="popup_not_visible.png", full_page=True)
                
                # Check for other modals that might be blocking (e.g. cookie banner, location prompt)
                return
            
            # Popup is visible! Let's get its HTML
            print("Popup visible. Dumping its HTML...")
            popup_html = await page.evaluate('''() => {
                const el = document.querySelector('input[placeholder="Search for your city"]');
                // find a generic parent container (e.g. the modal overlay)
                if(el) {
                    let parent = el.parentElement;
                    for(let i=0; i<5; i++) {
                        if(parent && parent.parentElement) parent = parent.parentElement;
                    }
                    return parent ? parent.innerHTML : 'No parent';
                }
                return 'No input found';
            }''')
            
            with open("popup_dump.html", "w", encoding="utf-8") as f:
                f.write(popup_html)
            print("Dumped popup HTML to popup_dump.html")
            
        except Exception as e:
            print("Error:", e)
        finally:
            await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
