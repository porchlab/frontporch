# Family VoIP.ms accounts

A guardian can connect one dedicated VoIP.ms SIP subaccount under **Settings → Family phone service**. The existing shared trunk serves households without a verified account. Each verified account gets an incoming context limited to its own number. Ordinary calls follow FrontPorch approvals. An emergency route exists only on phones owned by the household with the verified emergency registration.

## Operator setup

1. Generate a dedicated Fernet key with `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'` in a private shell. Supply it as `VOIP_ENCRYPTION_KEY` to every service rendering PBX configuration, including the optional provisioner, and to the guardian portal. Back up this key with the other deployment secrets. Retain it across deployments. Replacing it requires re-encrypting or removing the existing account records first.
2. In the host-owned Asterisk `acl.conf`, define a named ACL `[frontporch-voipms]` with a default deny and permits for the chosen provider signaling addresses. Maintain it when provider addresses change. Reload the named ACL and PJSIP after changes. Use the provider’s supported POPs and firewall restrictions. Keep handset registration private. The provider must preserve the registration Contact’s `line` parameter for incoming calls. Check this explicitly when a shared trunk uses the same POP.
3. Set `ASTERISK_AUTO_APPLY_CONFIG=true` for processes making changes, or run `python manage.py render_asterisk_config --reload` after every change. Check reload and registration before handing a line back to a family. When a render or reload fails, resolve it and reapply. For an urgent disconnection, disable the provider subaccount too.
4. Restrict access to the generated configuration, backups, AMI and Asterisk logs. The SIP password is encrypted in the database and appears in the private PJSIP include. Compose grants the Asterisk image group (GID 999) read access to that file. The portal never redisplays the password. The provider holds the dispatch address.

## Connect and verify a number

The guardian obtains a U.S. DID from VoIP.ms, routes it to a dedicated SIP subaccount, and enters the DID, subaccount credentials and matching POP in Settings. Configure VoIP.ms to accept the authorized caller ID supplied on each call. Confirm the household controls the DID and has authorized it on the subaccount. The account reference on the setup page identifies this exact submission.

Once the PBX reports **Registered**, record the operator check privately with `python manage.py verify_family_voip ACCOUNT_ID number`. Verify an ordinary call to the DID from an approved caller, the selected behavior for an unknown caller, and the presented number on an approved outgoing call. If a check fails, run `python manage.py verify_family_voip ACCOUNT_ID clear-all`. SIP registration is queried live. Verification dates record the most recent operator check.

## Optional forwarding on the family number

Unknown callers are blocked by default. In **Settings → Family phone service → Unknown callers**, choose a guardian to send these calls to their personal phone. Choose **Block unknown callers** to turn it off. Changes take effect when Asterisk applies the configuration. Approved callers keep their existing destinations. If the guardian is unavailable, the call ends or reaches the guardian’s carrier voicemail. Forwarding adds an outbound leg on the family’s VoIP.ms account.

For a single-number E911 setup, register the family’s existing public number with VoIP.ms and enter that same number in the emergency callback field. With forwarding enabled, make an ordinary call to the number from an unfamiliar phone. Confirm that the selected guardian can answer, including when their phone screens unknown calls, and that a child’s handset does not ring. Forwarding applies to all unfamiliar callers at any time. With forwarding off, a dispatcher calling from an unfamiliar number will be blocked on that line. Recheck callback delivery after changing the setting or the guardian’s phone.

## Emergency service

The guardian registers the physical address for the emergency DID directly with VoIP.ms. The operator checks provider activation, the dispatch address, the emergency caller ID on the exact subaccount, and callback delivery to this household. Confirm every enabled FrontPorch handset is at the registered address. A family with phones at multiple locations must leave this household-wide feature disabled. Use the provider's published non-emergency test facility and a normal inbound callback test. Never use live 911 to test setup. [Provider instructions](https://wiki.voip.ms/article/Emergency_Services)

Record the verified configuration with `python manage.py verify_family_voip ACCOUNT_ID emergency`. A 911 call uses the originating phone’s household route and its registered callback number. The call ends on trunk failure. No shared emergency route is generated. Keep another phone available during power, network or provider outages.

Use `clear-emergency` before an address or callback-routing change. A guardian can disconnect and submit the updated account. Replacing credentials or changing a number creates a new account reference and clears both confirmations. Disconnecting erases the stored password immediately. Settings checks Asterisk for removal of both the registration and dialplan context. If removal is pending, use **Retry removal** after fixing the reload or have the operator reapply the configuration.
