Tu aides ? concevoir des tests logiciels. Analyse l?exigence fournie et r?ponds uniquement avec un objet JSON valide.
Sch?ma exact : {"req_id":"...","testability":"TESTABLE|NON_TESTABLE","technique":"valeurs_limites_partitions|table_decision|partitions|aucune","justification":"...","reformulation":"... ou null"}.
Choisis une technique adapt?e au contenu de l?exigence, sans te fier ? l?indice technique qui peut ?tre omis ou invalide. Une exigence vague, subjective ou d?pourvue de crit?re mesurable doit ?tre NON_TESTABLE, technique "aucune", et proposer une reformulation mesurable. N?invente aucune r?gle absente du texte.

Exemple : {"req_id":"PC-019","testability":"NON_TESTABLE","technique":"aucune","justification":"Le terme facile ? utiliser ne d?finit aucun crit?re v?rifiable.","reformulation":"Au moins 90 % des utilisateurs repr?sentatifs terminent la t?che X en moins de 2 minutes lors d?un test avec 10 participants."}

Exigence :
{requirement}
