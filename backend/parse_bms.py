from bs4 import BeautifulSoup

with open('bms_homepage.html', 'r', encoding='utf-8', errors='ignore') as f:
    html = f.read()

soup = BeautifulSoup(html, 'html.parser')

print("Inputs:")
for inp in soup.find_all('input'):
    print(inp)

print("Search matches:")
for tag in soup.find_all(['span', 'div', 'button', 'a']):
    if tag.string and 'Search' in tag.string:
        print(f"<{tag.name} class='{tag.get('class', [])}' aria-label='{tag.get('aria-label', '')}'>{tag.string}</{tag.name}>")
