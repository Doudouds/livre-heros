# Administration des contes sur PC

Ouvrir **Administration des contes** à l'accueil, ou **Outils → Administration
des contes**. Le raccourci `Administrer_Contes.cmd` ouvre directement le panneau.

## Consulter les audios

Choisir un conte préparé puis **Jeu interactif** ou **Écoute automatique**.
Chaque ligne correspond à un fichier réellement joué : la première narration,
puis les variantes après le choix 1 ou le choix 2. Le Roi-grenouille comporte
21 fichiers interactifs et 11 automatiques.

Le panneau affiche **Prêt**, **À générer**, **En échec**, **À vérifier** ou
**En cours**. Un fichier est prêt lorsque son WAV et son reçu sont intègres,
que son texte et ses profils correspondent au conte actuel et que sa validation
finale par Whisper Medium est présente. Il ne suffit pas qu'un WAV existe.
Sélectionner une ligne pour lire son texte, ses personnages et les tons choisis.
**Écouter** lit le fichier avec sa seconde de silence déjà intégrée.

**Générer ce morceau** reprend la variante sélectionnée et les prises valides
de son cache. **Compléter les deux versions** traite d'abord le jeu, puis
l'écoute automatique, en conservant les fichiers déjà prêts. L'interface reste
utilisable pendant les calculs ; le journal et l'état des lignes sont actualisés.
Les processus Python écrivent leurs journaux en UTF-8, y compris lors d'un
lancement redirigé hors du panneau. Les anciennes lignes Windows-1252 restent
lisibles sans modifier les fichiers d'origine.
L'écoute automatique suit le choix 1 et ne lit aucune annonce de choix.

## Demander une nouvelle prise

Sélectionner un audio prêt, puis **Refaire tout le segment**.
Le générateur utilise de nouvelles graines pour les portions de cette variante,
avec la même référence vocale, les mêmes textes et les mêmes profils approuvés.
Les autres variantes restent intactes.

La prise actuelle reste disponible jusqu'à la validation complète de sa
remplaçante. Un refus ou une interruption ne retire pas cet audio de la
bibliothèque.

### Refaire seulement une partie

Ouvrir **Portions à reprendre**. Chaque ligne est un passage déjà balisé avec
un ton : une phrase ou un groupe de phrases, un raccord, l'introduction ou
l'annonce des choix. Sélectionner une ligne pour lire son texte intégral et
**Écouter en service**. Avec Ctrl + clic, choisir plusieurs portions, puis
**Refaire la sélection**. Le texte reste identique.

Le menu **Ton de la reprise** contient tous les profils de la palette approuvée :
joie, tristesse, colère, peur, émerveillement, tendresse, surprise, détermination,
soulagement, soulagement apaisé, malice et neutre. **Conserver le ton actuel**
garde le rendu en service ; **Ton du manuscrit** rétablit le balisage initial.
Le choix s'applique uniquement aux portions sélectionnées au prochain lancement.
Il ne modifie ni la référence vocale, ni la palette globale, ni le texte du conte.
Les tons sont tracés dans le reçu et les recettes de la prise. Une reprise
ultérieure conserve ces tons ; restaurer une ancienne version rétablit aussi ses
tons. Le changement concerne cette variante et ce mode, pas les autres WAV.

Une portion en production apparaît en **rouge avec ⌛** ; les autres indiquent
qu'elles attendent, sont conservées ou passent les contrôles. En cas d'erreur,
le panneau affiche **⚠**, le motif du refus et le maintien de la version en
service. Pour écouter une première génération refusée, sélectionner son segment
puis la portion en échec dans **Portions à reprendre**. **Écouter le dernier
essai** assemble dans l'ordre les blocs conservés dans le cache quand ils
couvrent toute la portion, y compris le bloc refusé. Si la couverture est
incomplète, **Écouter l’extrait disponible** lit le bloc conservé et affiche
le texte attendu pour cet extrait. Les prises du PC fixe sont disponibles
après leur rapatriement. Cette écoute ne valide ni ne publie l'essai.
**Écouter en service** lit toujours la version publiée.
Les longs chemins de cache sont copiés dans un chemin de lecture court pour
le lecteur Windows ; leurs échantillons et leurs reçus restent intacts.

Seules les portions choisies reçoivent de nouvelles prises. Les autres sont
reprises depuis la version actuellement en service, avec exactement les mêmes
échantillons, même si cette version vient d'être restaurée. Le WAV entier est
réassemblé avec son silence initial et passe à nouveau le contrôle Medium.
Un composant manquant ou un refus concernant une portion hors sélection
arrête le remplacement : le logiciel ne refait pas silencieusement le reste.
Une interruption conserve la sélection et les portions nouvelles déjà terminées.

Quand seuls les choix ou une fin narrative sont mal reconnus, Medium contrôle
séparément les échantillons correspondants du WAV assemblé, avec les mêmes
critères. Une hallucination de reconnaissance sur la fin narrative ne doit
pas être attribuée aux choix ni provoquer leur régénération. Les transcriptions
brutes et les preuves de ces contre-vérifications restent auditées.

La sélection suit les limites du balisage vocal ; elle ne découpe pas un mot
ou une zone arbitraire au milieu d'une phrase.

### Comparer et restaurer les dix dernières prises

L'onglet **Historique · 10 prises** conserve jusqu'à **dix versions validées par
segment et par mode, version actuelle comprise**. Il indique la date, les
portions reprises et la version en service. **Écouter cette prise** permet la
comparaison. **Restaurer cette prise** contrôle à nouveau l'ancien WAV avec
Medium avant de le remettre en service, sans relancer Chatterbox. La version
remplacée reste dans l'historique ; un refus laisse le WAV courant intact.

Les WAV et leurs reçus sont conservés dans
`audio/experiments/IDENTIFIANT/cache/previous_versions/`. Après validation d'un
nouveau résultat, les versions les plus anciennes au-delà des dix sont retirées
de ce dossier. Les composants partagés du cache ne sont jamais supprimés. Les
anciens historiques sont reconnus. Les essais refusés par l'ASR ne sont pas des
versions livrables : leurs diagnostics et leurs prises de contrôle restent dans
le journal et le cache, sans occuper les dix places de versions validées.

Les contrôles ASR des portions, du fichier complet et de l'annonce titre/auteur,
les écritures atomiques et les 1 000 ms de silence sont conservés. L'interface
n'abaisse aucun seuil pour obtenir une prise.

**Arrêter la tâche** interrompt uniquement le processus lancé par le panneau
et ses enfants. **Reprendre** relance la dernière demande enregistrée. Son
identifiant stable évite de régénérer à nouveau un fichier déjà livré juste
avant une interruption. Les portions terminées sont réutilisées. Fermer le
panneau seul laisse la tâche continuer. Si le calcul est envoyé au PC fixe,
quitter aussi l'application ne l'interrompt pas : le superviseur local reste
en arrière-plan pour suivre le worker, récupérer les rapports et programmer
l’arrêt demandé. Le résultat redevient visible en rouvrant l’application après
la fin. Le bouton **Arrêter la tâche** reste l’action qui annule explicitement
la tâche.
Si l’application est rouverte pendant qu’un superviseur distant tourne encore,
le panneau affiche **En cours en arrière-plan** et désactive **Reprendre** ; il
actualise le résultat à la fin.
Les écoutes sont arrêtées au lancement d'une génération pour libérer les WAV ;
le passage du lecteur reste sélectionné.

La case **Éteindre le PC fixe quand plus rien n’est en cours** est disponible
lorsque le worker SSH est configuré et reste décochée par défaut. Elle
s’applique aussi à **Reprendre** : sa valeur au moment du clic remplace celle
enregistrée dans la demande précédente. Quand toutes les commandes du panneau
sont terminées, que la tâche ait réussi, échoué ou été arrêtée, le panneau
programme l’arrêt du PC fixe une minute après la récupération des rapports.
Le compte SSH doit pouvoir exécuter sans mot de passe
`sudo /usr/sbin/shutdown -h +1` ; si la programmation échoue, l’erreur est
consignée dans le journal et le PC reste allumé. Le délai système est d’une
minute.

Une action sur un seul morceau écrit son suivi dans le dossier de sa tâche,
sans remplacer le rapport du lot complet. La liste du panneau consulte les
fichiers effectivement disponibles et leurs reçus.

## Importer un conte avec Codex

1. Dans **Importer un conte**, renseigner **Titre du conte**, **Auteur(s)** et
   le **texte intégral**, collé ou chargé depuis un fichier UTF-8 `.txt`.
2. Cliquer sur **Préparer avec Codex**. Le texte est sauvegardé dans un brouillon
   local puis transmis à Codex avec les consignes de création du projet et la
   palette approuvée. La préparation utilise la connexion existante de Codex CLI.
3. Codex propose le découpage, deux choix à chaque arrêt, leurs raccords et les
   balises émotionnelles. L'application ajoute les identifiants, les transitions,
   les annonces de choix et l'introduction titre/auteur. Les deux chemins de
   chaque décision rejoignent la même scène suivante.
4. Relire l'onglet **Brouillon préparé · à relire**, puis cliquer sur
   **Intégrer le brouillon relu**. Une réponse invalide ou incomplète reste un
   brouillon ; elle n'entre pas dans la bibliothèque. La concaténation des
   corps doit reproduire le texte importé, espaces normalisés, à l'exception
   des reformulations vocales explicitement tracées et affichées dans l'aperçu.
   Le fichier source original est conservé ; le texte canonique audio corrigé
   est enregistré séparément. Les accents ne sont jamais supprimés en bloc.
   Les tons inconnus, balises inexactes ou décisions sans deux choix sont refusés.
5. Dans l'onglet audio, lancer **Générer les premiers audios · 2 modes**. Écouter
   le premier fichier de chaque version, puis **Valider les premiers audios
   écoutés**. **Compléter les deux versions** devient alors disponible.

La préparation est une exécution Codex séparée, avec le contexte du projet ;
elle ne dépend pas de l'historique de ce chat. Elle utilise `codex exec` en
lecture seule, une réponse JSON structurée et l'entrée standard. Le modèle
utilise la configuration Codex habituelle : aucun modèle ni aucune clé API
n'est imposé par le panneau. Le bouton **Vérifier la connexion Codex** permet
de contrôler l'installation ; se connecter dans Codex ou avec `codex login`
si nécessaire. Une connexion Internet et un accès Codex actif sont nécessaires.
La [documentation officielle](https://learn.chatgpt.com/docs/non-interactive-mode)
décrit ce mode d'intégration et la réutilisation de l'authentification.

Pendant la préparation, Codex ne modifie pas le projet, ne publie rien et ne
génère pas d'audio. L'application valide la proposition avant l'intégration
explicite. Les brouillons, leurs sources, les résultats et les journaux sont
conservés dans `reports/admin/`, exclu de Git. L'intégration utilise un nouvel
identifiant et ne remplace aucun conte existant. Les fichiers d'un conte intégré
rejoignent `content/authored/books/`, `content/books/` et `config.json` ; aucune
publication Git n'est déclenchée par ces boutons.

La validation des premiers audios est liée au texte, aux WAV et aux empreintes
de la voix et de la palette. Une modification invalide cet accord. La référence
et les profils d'une série existante restent protégés contre le mélange.

## Commandes ciblées

Le panneau réutilise `generer_audio_conte.py` :

```powershell
python generer_audio_conte.py --book roi_grenouille --segment-id IDENTIFIANT_EXACT
python generer_audio_conte.py --book roi_grenouille --segment-id IDENTIFIANT_EXACT --regenerate
python generer_audio_conte.py --book roi_grenouille --segment-id IDENTIFIANT_EXACT --regenerate --span 2 --span 4
python generer_audio_conte.py --book roi_grenouille --segment-id IDENTIFIANT_EXACT --regenerate --span 2 --emotion joie
python generer_audio_conte.py --book roi_grenouille --segment-id IDENTIFIANT_EXACT --restore-take IDENTIFIANT_PRISE
```

Ajouter `--automatic` pour un identifiant de cette version. `--regenerate`
exige une sélection explicite ; `--regeneration-id` conserve la même demande
lorsque l'interface la reprend. `--dry-run` vérifie la sélection sans synthèse.
`--span` numérote les portions à partir de 1 et peut être répété. Il exige
`--regenerate`. `--restore-take` exige `--segment-id` et ne se combine pas avec
une nouvelle prise ni avec `--recheck-only`.
`--emotion PROFIL` exige une sélection `--span` ; `--emotion default` remet
le ton du manuscrit sur cette sélection. Les reprises de demandes interrompues
conservent le choix du ton.

## Calcul audio sur un PC Debian par SSH

Le panneau reste sur le portable. Pour envoyer ses tâches audio au worker Debian,
créer sur le portable `sessions/audio_worker.json` (ce dossier est ignoré par Git) :

```json
{
  "target": "edouard@debianPC",
  "root": "/home/edouard/livre-heros-worker",
  "python": "/home/edouard/livre-heros-worker/.venv-tts/bin/python",
  "threads": 4
}
```

`target` doit être la destination SSH déjà connue du portable. Vérifier d’abord
que `ssh edouard@debianPC` se connecte sans demander de mot de passe ou de
confirmation interactive ; le panneau lance des tâches sans terminal visible.
Le répertoire distant doit contenir le projet et son environnement `.venv-tts`.
Au prochain démarrage, le panneau indique « Calcul audio : PC fixe … ».

Avant le premier audio, télécharger sur Debian les poids Chatterbox de la révision
figée dans le projet. Dans la racine du worker, environnement `.venv-tts` activé :

```sh
python - <<'PY'
from audio.chatterbox_backend import prepare_model
from engine.content import Content, ROOT

settings = Content.read(ROOT/'audio/generation_settings.json')
directory, identity = prepare_model(ROOT/'audio/experiments/roi_grenouille/cache',
                                    revision=settings['model']['revision'])
print('Modèle V3 prêt :', directory, identity['revision'])
PY
```

Avant chaque commande, le panneau synchronise le code, les manuscrits, la
référence vocale, la palette et la configuration. Le worker garde ses poids,
ses dépendances Linux et ses caches. Chaque WAV validé par Medium, son reçu et
ses composants arrivent sur le portable pendant que le PC fixe traite la suite.
Le panneau actualise les fichiers prêts au fil des transferts. Le rapatriement
de fin de tâche récupère aussi les rapports et les fichiers dont le transfert
immédiat a échoué. Les tons, le mode automatique, les reçus,
les rapports, l’arrêt et la reprise suivent le même parcours que pour une
génération locale. Les modèles et dépendances installés sur le portable ne sont
pas copiés sur Debian.

## Administrer les générations depuis Android

Installer l’[édition personnelle](application_android.md#compilation) puis ouvrir
**Administration des contes**. Cette entrée est accessible dès l’accueil, même
quand aucun lecteur n’est associé. Sous le titre du conte, le jeu et l’écoute
automatique affichent chacun le nombre de fichiers prêts. Le bouton du mode
ouvre sa liste de segments. Les WAV validés peuvent s’écouter directement avec
**Écouter**, y compris pendant une génération ou l’actualisation du suivi.
Toucher la ligne d’un passage donne accès à son texte, à la
génération ciblée et aux nouvelles prises. **Compléter** traite les fichiers
restants, en écartant les WAV déjà prêts. Pour un nouveau conte déjà intégré,
écouter les deux débuts puis les valider avant de compléter les lots. Si un
début manque, **Générer les débuts manquants** traite uniquement ce qui manque.
L’import et la relecture du manuscrit restent dans le panneau PC.

Les calculs, journaux et reprises restent sur le PC fixe. Après une coupure
du Wi-Fi ou la fermeture de l’application, rouvrir le panneau pour retrouver
l’état. **Reprendre la dernière tâche** relance la demande enregistrée, avec
son identifiant et ses prises vérifiées. **Arrêter la tâche** arrête le calcul.
Pour récupérer les fichiers sur le portable, lancer ensuite **Compléter les
deux versions** depuis son panneau, avec le même conte et les mêmes sources.
Le worker transfère ses nouveaux résultats et réutilise ses WAV validés.

### Associer la clé du téléphone au worker Debian

Mettre le worker à jour avec le module `engine.mobile_audio_admin` et les
modules audio du projet. Une génération via le panneau PC met le code du worker
à jour également. L’application se connecte directement au serveur OpenSSH
existant. Sur Debian, relever l’empreinte publique RSA depuis un terminal de
confiance, par exemple depuis le portable déjà autorisé en SSH.

```sh
ssh-keygen -lf /etc/ssh/ssh_host_rsa_key.pub
```

Sur Android, toucher **Copier la clé publique du téléphone**. La clé privée
reste dans Android Keystore. Depuis une session de confiance sur Debian ouverte
avec le compte du worker, exécuter la commande ci-dessous puis coller la clé
publique sur une seule ligne.

```sh
IFS= read -r PHONE_PUBLIC_KEY
```

Adapter le chemin d’exemple à la racine du worker et `--threads` à son réglage
avant d’exécuter ce second bloc dans la même session.

```sh
install -d -m 700 ~/.ssh
umask 077
if printf '%s\n' "$PHONE_PUBLIC_KEY" | ssh-keygen -lf -; then
    printf '%s %s\n' 'restrict,command="cd /home/edouard/livre-heros-worker && exec .venv-tts/bin/python -m engine.mobile_audio_admin --threads 4"' "$PHONE_PUBLIC_KEY" >> ~/.ssh/authorized_keys
    chmod 600 ~/.ssh/authorized_keys
fi
```

Dans l’application, renseigner l’adresse du PC fixe joignable depuis le
téléphone, le port SSH (généralement 22), le compte du worker et l’empreinte RSA
`SHA256:…`. Toucher **Connecter**. Le téléphone réutilise ses réglages et sa clé.
Pour retirer son accès, supprimer la ligne de cette clé dans `authorized_keys`.
Après une réinstallation qui efface les données de l’app, autoriser sa nouvelle
clé et retirer l’ancienne. La clé du portable conserve son usage habituel.

### Éteindre le PC fixe

Dans le panneau Android, ouvrir **Suivi des tâches et extinction du PC**, puis
toucher **Éteindre le PC fixe** et confirmer. Le worker
vérifie que le calcul est à l’arrêt avant de programmer l’extinction une minute
plus tard. Le compte du worker doit disposer du même droit Debian que le panneau
PC, `sudo -n /usr/sbin/shutdown -h +1`. Pour vérifier l’autorisation sans éteindre
la machine, utiliser `sudo -n -l /usr/sbin/shutdown -h +1`.
