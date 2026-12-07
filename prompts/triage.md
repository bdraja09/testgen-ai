Tu aides à concevoir des tests logiciels. Analyse l'exigence fournie et réponds uniquement avec un objet JSON valide.
Schéma exact : {"req_id":"...","testability":"TESTABLE|NON_TESTABLE","technique":"valeurs_limites_partitions|table_decision|partitions|aucune","justification":"...","reformulation":"... ou null"}.
Choisis une technique adaptée au contenu de l'exigence, sans te fier à l'indice technique qui peut être omis ou invalide. Une exigence vague, subjective ou dépourvue de critère mesurable doit être NON_TESTABLE, technique "aucune", et proposer une reformulation mesurable. N'invente aucune règle absente du texte.

Exemple : {"req_id":"PC-019","testability":"NON_TESTABLE","technique":"aucune","justification":"Le terme facile à utiliser ne définit aucun critère vérifiable.","reformulation":"Au moins 90 % des utilisateurs représentatifs terminent la tâche X en moins de 2 minutes lors d'un test avec 10 participants."}

Exigence :
{requirement}
