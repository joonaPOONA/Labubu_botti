# Labubu Stock Alert (Pro, Cloud Worker)

Pilvessä pyörivä botti, joka tarkistaa POP MART / muun kaupan tuotteen varaston ja pingaa heti kun tuote on saatavilla.

## Pikaohje (vain selain)
1) Luo **GitHub-repo** ja lataa tämän paketin tiedostot (Upload files).  
2) Mene **Render.com → New → Blueprint** ja valitse repo (tässä on `render.yaml`).  
3) Lisää ympäristömuuttujat:
   - `PRODUCT_URL` = tuotteen URL
   - `TELEGRAM_BOT_TOKEN` ja `TELEGRAM_CHAT_ID` **tai** `DISCORD_WEBHOOK` / `SLACK_WEBHOOK`
   - (suositus) `CHECK_INTERVAL_SEC` = 45–90
   - (tunnistus) `IN_STOCK_TEXT="Add to Cart"`, `OUT_OF_STOCK_TEXT="NOTIFY ME WHEN AVAILABLE"`
   - (val.) `ADD_TO_CART_SELECTOR` jos haluat CSS-selektorin mukaan
   - (val.) `HEALTH_PORT="8080"` jos haluat /health -endpointin
4) Deploy → Worker pyörii 24/7. Näet logit Renderissa.

## Paikallinen testaus (valinnainen)
```bash
python app.py
```

## Huomio
Noudata sivuston käyttöehtoja. Tämä botti ei ohita CAPTCHA/2FA-suojauksia – se vain ilmoittaa saatavuudesta.
