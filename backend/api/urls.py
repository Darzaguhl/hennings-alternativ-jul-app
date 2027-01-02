from django.urls import include, path
from rest_framework import routers
from rest_framework_simplejwt.views import TokenRefreshView

from .venue_map import event_map, map_item, venue_map
from .artist_views import (
    ArtistApplicationViewSet, ArtistContactViewSet, ArtistNoteViewSet, ArtistViewSet, artist_application,
)
from .calendar_views import HotelBookingViewSet, HotelRequestViewSet, ProgrammeSlotViewSet
from .donor_intake_views import donor_inbox_ingest, donor_offer
from .newsletter import newsletter_confirm, newsletter_signup, newsletter_status
from .crm_views import (
    DonorContactViewSet, DonorMessageViewSet, DonorNoteViewSet, DonorViewSet, FoodItemViewSet, GuestCountViewSet, PlanLineViewSet,
    crm_forecast, crm_import, crm_plan_year, crm_summary,
)
from .social_views import social_identities, social_identity_detail, social_login, social_providers
from .views import (CommendationViewSet, RatingViewSet, StandingViewSet, EmailTokenObtainPairView, EventViewSet, InventoryCategoryViewSet,
                    InventoryItemViewSet, OppgaveSlotViewSet,
                    RegisterView, ShiftConflictViewSet,
                    ShiftViewSet, SkillViewSet, UserViewSet, X1SignupViewSet,
                    accept_invite, identify_inventory_photo, invite_preview,
                    oppgave_history, password_setup_preview, public_event,
                    public_skills, push_token, door_screen_code, wall_screen_feed, mat_screen_feed, mat_screen_order, mat_screen_act, my_plan, my_plan_drive_stop, my_plan_feedback, my_plan_hotel_request, my_hotel, my_hotel_request, signup_overview, signup_decide, signup_note, request_password_setup, set_password)

from .work_views import WorkPackageViewSet, WorkTaskViewSet

from .drive_views import DriveRunViewSet, DriveStopViewSet

router = routers.DefaultRouter()
router.register(r'users', UserViewSet)
router.register(r'events', EventViewSet)
router.register(r'shifts', ShiftViewSet)
router.register(r'shift-conflicts', ShiftConflictViewSet)
router.register(r'oppgave-slots', OppgaveSlotViewSet)
router.register(r'x1-signups', X1SignupViewSet)
router.register(r'skills', SkillViewSet)
router.register(r'inventory-categories', InventoryCategoryViewSet)
router.register(r'inventory-items', InventoryItemViewSet)
router.register(r'commendations', CommendationViewSet, basename='commendation')
router.register(r'ratings', RatingViewSet, basename='rating')
router.register(r'standings', StandingViewSet, basename='standing')
router.register(r'donors', DonorViewSet, basename='donor')
router.register(r'donor-contacts', DonorContactViewSet, basename='donor-contact')
router.register(r'donor-messages', DonorMessageViewSet, basename='donor-message')
router.register(r'donor-notes', DonorNoteViewSet, basename='donor-note')
router.register(r'artists', ArtistViewSet, basename='artist')
router.register(r'artist-applications', ArtistApplicationViewSet, basename='artist-application-record')
router.register(r'artist-contacts', ArtistContactViewSet, basename='artist-contact')
router.register(r'artist-notes', ArtistNoteViewSet, basename='artist-note')
router.register(r'programme', ProgrammeSlotViewSet, basename='programme-slot')
router.register(r'hotel-bookings', HotelBookingViewSet, basename='hotel-booking')
router.register(r'hotel-requests', HotelRequestViewSet, basename='hotel-request')
router.register(r'food-items', FoodItemViewSet, basename='food-item')
router.register(r'plan-lines', PlanLineViewSet, basename='plan-line')
router.register(r'work-packages', WorkPackageViewSet, basename='work-package')
router.register(r'work-tasks', WorkTaskViewSet, basename='work-task')
router.register(r'drive-runs', DriveRunViewSet, basename='drive-run')
router.register(r'drive-stops', DriveStopViewSet, basename='drive-stop')
router.register(r'guest-counts', GuestCountViewSet, basename='guest-count')

urlpatterns = [
    # Public registration
    path('register/', RegisterView.as_view(), name='register'),

    # Public read-only: the current event + oppgaver, for the website
    # signup page. See public_event's docstring for why this isn't just
    # EventViewSet/ShiftViewSet opened up to AllowAny.
    path('public/event/', public_event, name='public-event'),
    path('public/skills/', public_skills, name='public-skills'),

    # The app registers a phone for push notifications.
    path('push-token/', push_token, name='push-token'),

    # A screen at the entrance shows the check-in code, authorised by its own secret link.
    path('door-screen/', door_screen_code, name='door-screen'),
    path('wall-screen/', wall_screen_feed, name='wall-screen'),
    path('matserv/screen/', mat_screen_feed, name='matserv-screen'),
    path('matserv/screen/order/', mat_screen_order, name='matserv-order'),
    path('matserv/screen/orders/<int:order_id>/<str:action>/', mat_screen_act, name='matserv-act'),
    path('plan/', my_plan, name='my-plan'),
    path('my-hotel/', my_hotel, name='my-hotel'),
    path('signups/', signup_overview, name='signup-overview'),
    path('signups/decide/', signup_decide, name='signup-decide'),
    path('signups/note/', signup_note, name='signup-note'),
    path('my-hotel-request/', my_hotel_request, name='my-hotel-request'),
    path('plan/hotel-request/', my_plan_hotel_request, name='my-plan-hotel-request'),
    path('plan/feedback/', my_plan_feedback, name='my-plan-feedback'),
    path('plan/drive-stop/', my_plan_drive_stop, name='my-plan-drive-stop'),

    # Public: admin/staff invite accept flow
    path('invites/accept/', accept_invite, name='accept-invite'),
    path('invites/<str:token>/', invite_preview, name='invite-preview'),

    # Public: volunteer password-setup flow (set-password.html on the
    # website, and the app's own set-password screen)
    path('password-setup/confirm/', set_password, name='set-password'),
    path('password-setup/request/', request_password_setup, name='request-password-setup'),
    path('password-setup/<str:token>/', password_setup_preview, name='password-setup-preview'),

    # JWT token endpoints (login by email)
    path('token/', EmailTokenObtainPairView.as_view(), name='token_obtain_pair'),
    # Donor / food CRM (admin-only) -- see api/crm_views.py.
    path('crm/forecast/', crm_forecast, name='crm-forecast'),
    path('crm/plan-year/', crm_plan_year, name='crm-plan-year'),
    path('crm/summary/', crm_summary, name='crm-summary'),
    path('crm/inbox/ingest/', donor_inbox_ingest, name='donor-inbox-ingest'),
    path('public/donor-offer/', donor_offer, name='donor-offer'),
    path('public/newsletter/', newsletter_status, name='newsletter-status'),
    path('public/newsletter/signup/', newsletter_signup, name='newsletter-signup'),
    path('public/newsletter/confirm/', newsletter_confirm, name='newsletter-confirm'),
    path('public/artist-application/', artist_application, name='artist-application'),
    path('crm/import/', crm_import, name='crm-import'),
    # The Azure sign-in (Google, Apple, Meta, e-mail code) -- see api/social_views.py.
    path('auth/social/providers/', social_providers, name='social-providers'),
    path('auth/social/', social_login, name='social-login'),
    path('auth/social/identities/', social_identities, name='social-identities'),
    path('auth/social/identities/<str:provider>/', social_identity_detail, name='social-identity-detail'),
    path('token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),

    # Admin: cross-event history (signups vs. actual fill, for gauging
    # how much to oversubscribe per oppgave to cover no-shows)
    path('metrics/oppgave-history/', oppgave_history, name='oppgave-history'),

    # Best-effort AI suggestion for a donated-item photo -- see
    # api.ai.tasks.IdentifyInventoryPhoto. Doesn't save anything; the actual record
    # is created via POST inventory-items/ below.
    path('inventory/identify/', identify_inventory_photo, name='inventory-identify'),

    # DRF router endpoints
    path('events/<int:event_id>/map/', event_map, name='event-map'),
    path('events/<int:event_id>/map/<str:kind>/<str:key>/', map_item, name='event-map-item'),
    path('venue-map/', venue_map, name='venue-map'),
    path('', include(router.urls)),  # this exposes /users/, /events/, /shifts/, /skills/, /qrcodes/
]
