# MAXIAM NAS

Mini-NAS domestico con intelligenza artificiale locale su **Samsung Galaxy A52s** (Termux, senza root).

- **FileBrowser** (porta 8080): gestione file dal browser
- **App MAXIAM NAS** (porta 8090): stato del telefono, caricamento file, riassunti IA
- **IA locale**: `llama.cpp` + Qwen2.5 1.5B; riassunti (`inbox_ai`) e post social con hashtag (`inbox_social`)
- **Controllo siti**: avvisi se un sito non risponde (`~/nas/config/siti.txt`, notifiche ntfy)
- **Prezzi**: storico, minimo/media/massimo, consiglio d'acquisto, coupon e offerte lampo Amazon, avvisi
- **Sito web**: scarica, modifica e pubblica su Aruba via FTP con backup automatico e ripristino
- **Aggiornamento automatico**: il telefono controlla questo archivio ogni ora

## Installazione dell'aggiornamento automatico (una volta sola, in Termux)

```bash
pkg install -y git && git clone --depth 1 https://github.com/maxiamadv-jpg/maxiam-nas ~/nas/repo && bash ~/nas/repo/aggiorna.sh --force
```

## Struttura

| Percorso | Contenuto |
|---|---|
| `aggiorna.sh` | aggiornamento automatico con controllo del codice e ritorno alla versione precedente |
| `scripts/setup_nas.sh` | installazione iniziale (pacchetti, FileBrowser, compilazione llama.cpp) |
| `scripts/start_all.sh` | avvio/arresto/stato dei servizi con riavvio automatico |
| `scripts/installa_step2.sh` | installazione app e modello IA |
| `app/nas_guardian.py` | app web (porta 8090) |
| `app/ai_folder_watcher.py` | riassunti automatici di `inbox_ai` |
| `app/nas_common.py` | funzioni condivise |

## Sicurezza

Questo archivio contiene **solo programmi**. Dati, password (`nas.conf`) e database restano sul telefono e non vengono mai modificati dagli aggiornamenti.

Registro aggiornamenti sul telefono: `~/nas/update.log`
