# 🎮 Robot d'alerte PS5 → Telegram

Le robot tourne gratuitement sur GitHub, 24 h/24. Il vérifie chaque page produit **toutes les 60 secondes**.
Dès qu'une PS5 est **en stock, vendue par l'enseigne elle-même, au prix normal**, il t'envoie un message Telegram.
Le message est envoyé 3 fois pour être sûr que ton téléphone sonne.

Filtres de fiabilité : la page doit être une vraie console PS5 de marque **Sony**, neuve,
vendue par l'enseigne elle-même (Amazon, Fnac, Boulanger, Leclerc…), jamais par un vendeur tiers.
Le reconditionné, l'occasion, l'import et la précommande sont écartés.
Si une date de livraison est affichée et qu'elle tombe **après le 24 décembre**, pas d'alerte.
Si la date n'est pas lisible, l'alerte part quand même avec la mention « date de livraison non lue ».

Prix maximum (prix officiels Sony) : Digital 599,99 € · Standard 649,99 € · Pro 899,99 €.
Les offres de vendeurs tiers (marketplace) et les prix gonflés sont ignorés.

Chaque matin à 9 h, il t'envoie un petit message silencieux « 💓 Robot PS5 actif ».
Ce message liste les sites qu'il arrive à lire. Si tu ne le reçois pas, c'est que le robot est arrêté.

---

## 1. Telegram (5 min)

1. Dans Telegram, ouvre **@BotFather** → `/mybots` → choisis ton robot existant → **API Token**. Copie le token.
   Si tu préfères un robot neuf, fais `/newbot` à la place.
2. Ouvre la discussion avec ton robot et envoie-lui `/start`.
3. Récupère ton identifiant de discussion (**chat id**). Ouvre dans ton navigateur
   `https://api.telegram.org/bot<TON_TOKEN>/getUpdates` et repère `"chat":{"id":123456789`.
   Si la page est vide (par exemple parce que ton ancien robot OL utilise encore le token), écris à **@userinfobot** : il te donne ton id.
4. **Pour que ça sonne fort** : dans la discussion avec le robot, appuie sur le nom → **Notifications** →
   active-les et choisis un son bien audible. Sur Android, tu peux aussi l'autoriser à passer outre le mode Ne pas déranger.
   Fais pareil dans les réglages de notifications Telegram du téléphone.

## 2. GitHub (10 min)

1. Crée un compte sur github.com si tu n'en as pas.
2. **New repository** → nom `ps5-watch` → **Public**.
   Public = minutes gratuites illimitées. Ton token reste secret, il est stocké à part.
3. **Add file → Upload files** : glisse `watcher.py`, `products.json`, `requirements.txt`, `README.md` → **Commit**.
4. Le dossier caché `.github` passe souvent mal en glisser-déposer. Fais plutôt **Add file → Create new file**,
   tape comme nom `.github/workflows/ps5.yml` et colle le contenu du fichier `ps5.yml` → **Commit**.
5. **Settings → Secrets and variables → Actions → New repository secret**, deux fois :
   - `TELEGRAM_BOT_TOKEN` = le token du robot
   - `TELEGRAM_CHAT_ID` = ton chat id
6. Onglet **Actions** → active les workflows si GitHub le demande → **Surveillance PS5** → **Run workflow**
   (laisse « test » coché). Dans la minute, tu dois recevoir « 🧪 Test : le robot PS5 fonctionne ».

Ensuite, c'est automatique : il tourne en continu et se relance tout seul toutes les ~5 h 40.

## 3. Ajouter des magasins (`products.json`)

Sur GitHub, ouvre `products.json` → icône crayon. Pour chaque ligne « (à compléter) » :
va sur le site, ouvre la **fiche de la PS5 vendue par l'enseigne**, copie l'adresse et colle-la dans `"url"`.
`seller` = nom du vendeur officiel en minuscules (`fnac`, `amazon`, `boulanger`…). Il sert à écarter les vendeurs tiers.
Enregistre : le changement est pris en compte à la prochaine relance.

## Sony (PlayStation Direct)

Les pages Sony sont lues avec un **vrai navigateur Chrome** : le robot attend que la page s'affiche,
puis ne lit que ce qu'un humain voit à l'écran. S'il tombe sur la **file d'attente Sony**
(qui s'active au moment des remises en stock), il t'alerte immédiatement.

## Bon à savoir

- **Certains sites bloquent les robots** (souvent Amazon, Fnac, Cdiscount). Le message de 9 h te dit quels sites sont lisibles (✅) ou bloqués (⚠️).
  Pour les sites bloqués, garde les alertes Dealabs et StockSonar en complément.
- Le robot relaie aussi les alertes du canal public **@radarps5** (PS5 Pro), mais seulement quand le prix est ≤ 899,99 €.
- Le stock **en magasin** (Carrefour, Leclerc) n'est pas visible de façon fiable en ligne. L'appli Dealabs reste la meilleure source pour ça.
- Le robot ne fait **jamais** d'achat : il te prévient, et c'est toi qui commandes.
- Pour l'arrêter après Noël : onglet **Actions** → **Surveillance PS5** → **⋯** → **Disable workflow**.
  Ça compte, car l'usage de GitHub Actions est prévu pour des projets de code : n'en abuse pas au-delà de ce besoin ponctuel.
