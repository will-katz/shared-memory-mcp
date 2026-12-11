-- Native Cursor/Codex clients for workspace handoffs. Digests only.
INSERT OR REPLACE INTO memory_clients(token_hash,workspace,can_write) VALUES ('a67b9e2d76a1f7244b61eae85503891ee140e9dbfd3cf47cac26cda732a39db5','handoffs',1);
INSERT OR REPLACE INTO handoff_clients(token_hash,workspace,agent) VALUES ('081ea7ab81900928ce8a0d9b34f951eb0d79a6df9c82b18336ad3547ce02bca9','handoffs','cursor');
INSERT OR REPLACE INTO memory_clients(token_hash,workspace,can_write) VALUES ('7cf441c1a8247637ef3b4a421e82410cb9b7359f9e6e8da20c87b602c7af0b7b','handoffs',1);
INSERT OR REPLACE INTO handoff_clients(token_hash,workspace,agent) VALUES ('01175b67a19509980e627c481a661d856a569dbfe0b657ac3e64093bc5c047b3','handoffs','codex');
INSERT OR REPLACE INTO memory_clients(token_hash,workspace,can_write) VALUES ('b38669e3166be0c868ef350abc6582210f824ebf10a741b3338d4f0437819c05','handoffs',0);
