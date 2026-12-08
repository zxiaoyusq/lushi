"""Public issuer identity compiled into the distributed client; contains no private key.

Changing the service URL does not change this trust root. Key rotation requires a
new client build. This is integrity checking, not a claim of source-code tamper resistance.
"""

PUBLIC_KEY_B64 = "NNvFcFXR2JRPuZXyIibjK71GqRyrpSB6V7GfbOgEwII"
