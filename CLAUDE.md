# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Projet

`stt_reunion` — projet en cours d'initialisation (aucun code source présent à ce jour).

## Outils disponibles (RTK)

Les commandes autorisées dans ce workspace passent par `rtk` :

```bash
rtk ls <path>       # lister des fichiers
rtk find <pattern>  # rechercher des fichiers
rtk git <args>      # opérations git
rtk read <path>     # lire un fichier
rtk init <args>     # initialiser des composants
```

Le hook RTK est configuré globalement (`~/.claude/settings.json`) pour intercepter les appels Bash via `rtk hook claude`.
