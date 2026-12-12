from apps.common.admin import auto_register

from .models import (
    Banner,
    BlogCategory,
    BlogPost,
    ContactSubmission,
    FeaturedSection,
    Menu,
    NewsletterSubscriber,
    Partner,
    SiteFAQ,
    StaticPage,
    Testimonial,
)

auto_register(
    Banner,
    FeaturedSection,
    Testimonial,
    Partner,
    StaticPage,
    SiteFAQ,
    BlogCategory,
    BlogPost,
    Menu,
    ContactSubmission,
    NewsletterSubscriber,
)
