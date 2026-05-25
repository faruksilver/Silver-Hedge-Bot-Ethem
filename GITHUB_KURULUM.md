# GitHub'a Yükleme Rehberi

## 1. GitHub Hesabı Aç
https://github.com → Sign up (ücretsiz)

## 2. Yeni Repo Oluştur
- Sağ üst + → "New repository"
- İsim: `silver-dca-bot`
- "Private" seç (API key güvenliği için)
- "Initialize with README" işaretle
- Create repository

## 3. Dosyaları Yükle (Kolay Yol — Tarayıcıdan)
- Repo sayfasında "Add file" → "Upload files"
- Şu dosyaları sürükle bırak:
  - silver_bot.py
  - silver-dashboard.html
  - config.toml
- "Commit changes" tıkla

## 4. Dashboard'ı Siteye Koy (GitHub Pages — Ücretsiz)
- Repo → Settings → Pages
- Source: "Deploy from branch"
- Branch: main, / (root)
- Save → birkaç dakika sonra:
  https://KULLANICI_ADIN.github.io/silver-dca-bot/silver-dashboard.html

## 5. Güvenlik — API Key'i Asla GitHub'a Koyma!
config.toml içinde gerçek key varsa:
- .gitignore dosyası oluştur
- İçine yaz: config.toml
- Bu dosya repoya yüklenmez

## 6. CMD ile GitHub (İleri Seviye)
```
# Git yüklü değilse: https://git-scm.com/download/win
git init
git add silver_bot.py silver-dashboard.html
git commit -m "Silver bot v5"
git remote add origin https://github.com/KULLANICI/silver-dca-bot.git
git push -u origin main
```
