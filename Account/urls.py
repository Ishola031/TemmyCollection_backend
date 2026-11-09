from django.urls import path
from .import views
from rest_framework_simplejwt.views import TokenRefreshView



urlpatterns =[
    # path('apitext/', views.apitext),
    path('checkemail/', views.CheckEmail),
    path('verifyemail/', views.sendVerifyEmailCode),
    path('reverifyemail/', views.ResendVerifyEmailCode),
    path('user/register/', views.CreateUser.as_view()),
    path('resend_status/', views.resend_status),
    path('userdetail/', views.userDetails),
    path('updateuserdetail/', views.updateUserDetailsApi),

    
    # PASSWORD RESET
    path(
        'password/reset/',
        views.request_password_reset,
    ),
    path(
        'password/reset/confirm/',
        views.confirm_password_reset,
    ),



    # TOKEN API URL 
    path('token/', views.CustomTokenObtainPairView.as_view()),
    path('token/refresh/', views.CustomRefreshTokenView.as_view()),
    path('logout/', views.LogoutView),
    path('isauthenticated/', views.is_authenticated),


    # 
    
]

