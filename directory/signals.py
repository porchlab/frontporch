from django.conf import settings
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_delete
from django.dispatch import receiver

from directory.asterisk.autoreload import schedule_asterisk_configuration_apply
from directory.services import cancel_invalid_group_invitations, lock_conference_groups
from directory.models import (
    Child,
    ChildConnection,
    ChildBlackoutPeriod,
    ChildLandline,
    ChildLandlineDialShortcut,
    ConferenceGroup,
    Device,
    DialShortcut,
    ExternalContactPermission,
    ExternalNumberExtension,
    ExternalPhoneNumber,
    Family,
    FamilyContact,
    FamilyVoipAccount,
    Parent,
    PublicPhoneNumber,
    WireGuardPeer,
)


@receiver(post_save, sender=ChildConnection)
@receiver(post_delete, sender=ChildConnection)
@receiver(post_save, sender=FamilyVoipAccount)
@receiver(post_delete, sender=FamilyVoipAccount)
@receiver(post_save, sender=Family)
@receiver(post_save, sender=Parent)
@receiver(post_save, sender=Child)
@receiver(post_save, sender=ChildBlackoutPeriod)
@receiver(post_save, sender=ChildLandline)
@receiver(post_save, sender=ChildLandlineDialShortcut)
@receiver(post_save, sender=ConferenceGroup)
@receiver(post_save, sender=Device)
@receiver(post_save, sender=WireGuardPeer)
@receiver(post_delete, sender=WireGuardPeer)
@receiver(post_save, sender=ExternalPhoneNumber)
@receiver(post_save, sender=ExternalNumberExtension)
@receiver(post_save, sender=FamilyContact)
@receiver(post_save, sender=PublicPhoneNumber)
@receiver(post_save, sender=ExternalContactPermission)
@receiver(post_save, sender=DialShortcut)
@receiver(post_delete, sender=Family)
@receiver(post_delete, sender=Parent)
@receiver(post_delete, sender=Child)
@receiver(post_delete, sender=ChildBlackoutPeriod)
@receiver(post_delete, sender=ChildLandline)
@receiver(post_delete, sender=ChildLandlineDialShortcut)
@receiver(post_delete, sender=ConferenceGroup)
@receiver(post_delete, sender=Device)
@receiver(post_delete, sender=ExternalPhoneNumber)
@receiver(post_delete, sender=ExternalNumberExtension)
@receiver(post_delete, sender=FamilyContact)
@receiver(post_delete, sender=PublicPhoneNumber)
@receiver(post_delete, sender=ExternalContactPermission)
@receiver(post_delete, sender=DialShortcut)
def apply_asterisk_configuration_after_model_change(**kwargs):
    schedule_asterisk_configuration_apply()


@receiver(m2m_changed, sender=ConferenceGroup.members.through)
def apply_asterisk_configuration_after_conference_members_change(
    action, instance, reverse, pk_set, **kwargs
):
    if action in {"pre_add", "pre_remove", "pre_clear"}:
        group_ids = (
            instance.conference_groups.values_list("pk", flat=True)
            if reverse and action == "pre_clear"
            else pk_set if reverse else [instance.pk]
        )
        lock_conference_groups(group_ids)
    if action in {"post_add", "post_remove", "post_clear"}:
        cancel_invalid_group_invitations()
        schedule_asterisk_configuration_apply()


@receiver(post_delete, sender=Child)
def cancel_group_invitations_after_child_deletion(**kwargs):
    # Cascading removal of a child's memberships does not emit m2m_changed.
    cancel_invalid_group_invitations()


@receiver(pre_delete, sender=Child)
def lock_groups_before_child_deletion(instance, **kwargs):
    lock_conference_groups(instance.conference_groups.values_list("pk", flat=True))

@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def apply_forwarding_after_user_status_change(instance, created, update_fields, **kwargs):
    if created or (update_fields is not None and "is_active" not in update_fields):
        return
    if FamilyVoipAccount.objects.filter(forwarding_guardian__user_id=instance.pk).exists():
        schedule_asterisk_configuration_apply()
