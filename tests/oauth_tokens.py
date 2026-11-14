"""Stored provider OAuth tokens, encrypted with the service key as the native owner keeps them."""
from service_keys import oauth_decrypt as decrypt, oauth_encrypt as encrypt  # noqa: F401
