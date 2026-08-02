# Module: kms
# Purpose: KMS keyring + key-encryption keys (KEK) that WRAP the envelope DEK
# which encrypts the venue signing key (VSK) at rest. CUSTODY METADATA ONLY —
# this module declares key containers, rotation, and IAM. It NEVER holds VSK/DEK
# material and NEVER performs the venue signature (see plan6 report §11: KMS
# protects the envelope, it is not the signing key; KMS-native signing is a
# separate, gated compatibility question).
#
# Durable/stateful -> prevent_destroy = true on keyring and keys. Testnet and
# future-mainnet keys are SEPARATE (keys[] is env-scoped).

resource "google_kms_key_ring" "ring" {
  project  = var.project_id
  name     = var.keyring
  location = var.location

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_kms_crypto_key" "key" {
  for_each = { for k in var.keys : k.name => k }

  key_ring        = google_kms_key_ring.ring.id
  name            = each.value.name
  purpose         = each.value.purpose         # ENCRYPT_DECRYPT (KEK) by default
  rotation_period = each.value.rotation_period # e.g. "7776000s" (90d)

  version_template {
    algorithm        = each.value.algorithm
    protection_level = each.value.protection_level # SOFTWARE | HSM (future-mainnet)
  }

  # Keys are custody-critical: never destroyed by a plan. Destruction of a key
  # renders all data it wrapped unrecoverable.
  lifecycle {
    prevent_destroy = true
  }
}

# Least-privilege key IAM: grant encrypt/decrypt (or signer) to named SAs only.
# No wildcard members. Roles restricted to crypto operations, never admin.
resource "google_kms_crypto_key_iam_member" "grant" {
  for_each = { for g in var.key_grants : "${g.key}:${g.member}:${g.role}" => g }

  crypto_key_id = google_kms_crypto_key.key[each.value.key].id
  role          = each.value.role # e.g. roles/cloudkms.cryptoKeyEncrypterDecrypter
  member        = each.value.member

  lifecycle {
    precondition {
      condition     = !can(regex("allUsers|allAuthenticatedUsers", each.value.member))
      error_message = "KMS key grants must not use wildcard members."
    }
  }
}
