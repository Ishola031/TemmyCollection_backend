from django.shortcuts import render, redirect
from .models import Account, EmailVerification, PendingSignup
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from .serializers import UserSerializer, AdminUserSerializer, UserInfoSerializer
from rest_framework import generics
from rest_framework.decorators import api_view, permission_classes, authentication_classes
from django.contrib.auth.hashers import make_password, check_password
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.conf import settings
from django.utils import timezone
from django.core.cache import cache
import random
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework import status
from rest_framework.views import APIView
from django.contrib.auth import authenticate
from django.contrib.auth.decorators import login_required
from allauth.socialaccount.models import SocialAccount, SocialToken
from django.http import HttpResponseRedirect



from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.utils.http import (
    urlsafe_base64_encode,
    urlsafe_base64_decode,
)
from django.utils.encoding import force_bytes, force_str
from django.contrib.auth import get_user_model
import logging


# Create your views here.
@api_view(['GET'])
@permission_classes([AllowAny])
def CheckEmail(request):
    email = request.GET.get('email')
    print(email)
    try:
        email= Account.objects.get(email=email)
    except Account.DoesNotExist:
        return Response({ "unregistered":'email is not registered to an account yet'},status=404)
    return Response({"registered":'email found'},status=200)


@api_view(['POST'])
@permission_classes([AllowAny])
def sendVerifyEmailCode(request):
    try:
        email = request.data.get("email")
        first_Name = request.data.get("first_Name")
        last_Name = request.data.get("last_Name")
        email = request.data.get("email") 
        password = request.data.get("password")

        if not email:
            return Response({"error": "email is required"})

        if Account.objects.filter(email=email).exists():
            return Response({"error": "email is already used"})

        otp = str(random.randint(100000, 999999))
        hashed_otp = make_password(otp)


        PendingSignup.objects.update_or_create(
            email=email,
            defaults={
                "first_name": first_Name,
                "last_name": last_Name,
                "password": make_password(password),
            }
        )
        print("OTP:", otp)
        # send_verify_email_code.delay(email ,otp)
        user_html_content = render_to_string(
            "email/verifyemail.html",
            {
                "code": otp
            }
        )
        user_email_message = EmailMultiAlternatives(
            subject="Email verification",
            body="Email verification.",
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[email],
        )

        user_email_message.attach_alternative(user_html_content, "text/html")
        user_email_message.send(fail_silently=False)

        EmailVerification.objects.update_or_create(
            email=email,
            defaults={"code": hashed_otp}
        )
        return Response({"success": "Verification code sent!"})

    except Exception as e:
        print("Send verification error:", str(e))
        return Response({"error": "couldn't send code"})

class CreateUser(generics.CreateAPIView):
    serializer_class = UserSerializer
    queryset = Account.objects.all()
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)

        if not serializer.is_valid():
            return Response(serializer.errors, status=400)

        code = serializer.validated_data['code']
        email = serializer.validated_data['email']

        try:
            Account.objects.get(email=email)
            return Response({"error": "email is already used"}, status=400)
        except Account.DoesNotExist:
            pass

        try:
            record = EmailVerification.objects.get(email=email)
        except EmailVerification.DoesNotExist:
            return Response({"error": "Resend code and verify your email"}, status=400)

        if not check_password(code, record.code):
            return Response({"error": "Invalid code"}, status=400)

        if record.is_expired():
            return Response({"error": "Code expired"}, status=400)

        record.delete()
        serializer.save()

        return Response({"success": "Account Created"}, status=201)

class UserDetailView(generics.RetrieveUpdateAPIView):
    queryset = Account.objects.all()
    serializer_class = UserSerializer
    permission_classes = [IsAuthenticated]
    
    def get_object(self):
        return self.request.user


@api_view(['POST'])
@permission_classes([AllowAny])
def ResendVerifyEmailCode(request):
    try:
        email = request.data.get("email")

        if not email:
            return Response({"error": "email is required"})

        if Account.objects.filter(email=email).exists():
            return Response({"error": "email is already used"})

        otp = str(random.randint(100000, 999999))
        hashed_otp = make_password(otp)

        print("OTP:", otp)

        # send_verify_email_code.delay(email ,otp)
        user_html_content = render_to_string(
            "email/verifyemail.html",
            {
                "code": otp
            }
        )

        user_email_message = EmailMultiAlternatives(
            subject="Email verification",
            body="Email verification.",
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[email],
        )

        user_email_message.attach_alternative(user_html_content, "text/html")
        user_email_message.send(fail_silently=False)

        EmailVerification.objects.update_or_create(
            email=email,
            defaults={"code": hashed_otp}
        )
        obj = EmailVerification.objects.get(email=email)

        cooldown = 60 
        elapsed = (timezone.now() - obj.created_at).total_seconds()
        remaining = cooldown - elapsed

        return Response({"success": "Verification code sent!", "remaining": int(remaining)})

    except Exception as e:
        print("Send verification error:", str(e))
        return Response({"error": "couldn't send code"})


@api_view(['GET'])
@permission_classes([AllowAny])
def resend_status(request):
    email = request.GET.get("email")
    formData = PendingSignup.objects.filter(email=email).first()

    if not formData:
        return Response(
            {"error": "Registration Error"},
            status=400
        )
    
    if formData.is_expired():
        return Response({"error": "Registration Error"},status=400)
    
    try:
        obj = EmailVerification.objects.filter(email=email).latest("created_at")
        created = obj.created_at
    except EmailVerification.DoesNotExist:
        return Response({"can_resend": True, "remaining": 0})
    
    cooldown = 60 
    elapsed = (timezone.now() - created).total_seconds()

    remaining = cooldown - elapsed

    if remaining > 0:
        return Response({
            "can_resend": False,
            "remaining": int(remaining),
        })

    return Response({
        "can_resend": True,
        "remaining": 0,
    })
        
class CustomTokenObtainPairView(TokenObtainPairView):
    def post(self, request, *items, **kwargs):
        # 1. Let SimpleJWT authenticate the user and generate tokens
        response = super().post(request, *items, **kwargs)
        
        if response.status_code == status.HTTP_200_OK:
            tokens = response.data
            access_token = tokens['access']
            refresh_token = tokens['refresh']
            
            # 2. Clear tokens from the JSON response body so JavaScript can't read them
            response.data = {'success': True}

            # 3. Set the Access Token Cookie
            response.set_cookie(
                key='access_token',
                value=access_token,
                max_age=15 * 60,
                httponly=True,     
                samesite='Lax',    
                secure=False,      
                path='/'
            )
            
            # 4. Set the Refresh Token Cookie (Optional, but recommended for persisting sessions)
            if refresh_token:
                response.set_cookie(
                    key='refresh_token',
                    value=refresh_token,
                    max_age=7 * 24 * 60 * 60, 
                    httponly=True,
                    samesite='Lax',
                    secure=False,
                    path='/'
                )
                
            return response
        else:
            return Response({'success': False})
        
class CustomRefreshTokenView(TokenRefreshView):
    def post(self, request, *args, **kwargs):
        try:
            refresh_token = request.COOKIES.get('refresh_token')
            request.data['refresh'] = refresh_token
            response = super().post(request, *args, **kwargs)
            tokens = response.data
            access_token = tokens['access']

            res = Response()
            res.data = {'refreshed': True}

            res.set_cookie(
                key='access_token',
                value=access_token,
                httponly=True,     # Keeps token safe from XSS attacks
                max_age= 15 * 60,    
                samesite='Lax',    # CSRF protection
                secure=False,      # Set to True in production (HTTPS)
                path='/'
            )
            return res
        except:
            return Response()


@api_view(['POST'])    
@permission_classes([IsAuthenticated]) 
def LogoutView(request):
    try:
        res = Response()
        res.data = {'success': True}
        res.delete_cookie('access_token', path='/', samesite='None')
        res.delete_cookie('refresh_token', path='/', samesite='None')

        return res
    except:
        return Response({'success': False})


@api_view(['POST', 'GET'])
@permission_classes([AllowAny]) 
def is_authenticated(request):
    if request.user and request.user.is_authenticated:
        return Response({'isAuthenticated': True, 'user': UserSerializer(request.user).data})
    return Response({'isAuthenticated': False, 'user': None}, status=401)


@login_required
def google_login_callback(request):
    user = request.user
    
    refresh = RefreshToken.for_user(user)
    access_token = str(refresh.access_token)
    refresh_token = str(refresh)

    response = HttpResponseRedirect("http://localhost:3000/login/callback")

    response.set_cookie(
        key='access_token',
        value=access_token,
        max_age=30,
        httponly=True,   
        secure=False,    
        samesite='Lax'
    )

    response.set_cookie(
        key='refresh_token',
        value=refresh_token,
        max_age=7 * 24 * 60 * 60, 
        httponly=True,
        secure=False,    
        samesite='Lax'
    )

    return response

@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
def admin_login(request):
    email = request.data.get('email')
    password = request.data.get('password')
    print(request.data)

    user = authenticate(email=email, password=password)

    if user is None:
        return Response({'message': 'Invalid credentials'}, status=status.HTTP_401_UNAUTHORIZED)
    
    if not user.is_staff:
        return Response({'message': 'You are not authorized to access the admin site.'}, status=status.HTTP_403_FORBIDDEN)
    

    refresh = RefreshToken.for_user(user)
    refresh_token = str(refresh)
    access_token = str(refresh.access_token)
    res = Response()
    res.data = {'success': 'login successful'}

    res.set_cookie(
        key='access_token',
        value=access_token,
        max_age= 15 * 60,
        httponly=True,     
        samesite='Lax',    
        secure=False,      
        path='/'
    )
            
    
    if refresh_token:
        res.set_cookie(
            key='refresh_token',
            value=refresh_token,
            max_age=7 * 24 * 60 * 60, 
            httponly=True,
            samesite='Lax',
            secure=False,
            path='/'
        )
                
    return res

@api_view(['POST'])
@permission_classes([AllowAny])
def admin_signup(request):
    data = request.data
    password = data.get('')
    password2 = data.get('')
    print(data)
    if password != password2:
        return Response()
    
    serializer = AdminUserSerializer(data={**data}, partial = True)
    if serializer.is_valid():
        serializer.save(password=make_password(data.get('password')), is_not_user=True)
        return Response({'success': 'Account Created successfully'}, status=200)
    return Response({'s': serializer.errors,'error': 'Error, Please try again later.'})


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def IsAdminAuthenticated(request):
    user = request.user
    if user.is_staff:
        return Response({'isAuthorized': True}, status=status.HTTP_200_OK)
    return Response({'isAuthorized': False}, status=status.HTTP_401_UNAUTHORIZED)



@api_view(['GET'])
@permission_classes([IsAuthenticated])
def userDetails(request):
    user = request.user
    serializer = UserSerializer(user)
    return Response(serializer.data)


@api_view(['PUT', 'PATCH'])
@permission_classes([IsAuthenticated])
def updateUserDetailsApi(request):
    user = request.user
    serializer = UserInfoSerializer(user, data={**request.data}, partial=True)
    print(request.data)
    if serializer.is_valid():
        serializer.last_name = request.data.get('last_name')
        serializer.save()
        return Response(serializer.data)
    return Response(serializer.errors)

    
    

logger = logging.getLogger(__name__)

password_reset_token_generator = PasswordResetTokenGenerator()


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def request_password_reset(request):
    email = request.data.get("email", "").strip()

    if not email:
        return Response(
            {"message": "Email address is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Always return the same success message to prevent
    # revealing whether an email belongs to an account.
    response_data = {
        "success": True,
        "message": (
            "If an account exists with this email, "
            "password reset instructions will be sent."
        ),
    }

    user = Account.objects.filter(
        email__iexact=email,
        is_active=True,
        is_banned=False,
    ).first()

    if not user:
        return Response(response_data, status=status.HTTP_200_OK)

    try:
        uid = urlsafe_base64_encode(force_bytes(user.pk))

        token = password_reset_token_generator.make_token(user)

        frontend_url = settings.FRONTEND_URL.rstrip("/")

        reset_link = (
            f"{frontend_url}/reset-password"
            f"?uid={uid}&token={token}"
        )

        # Generate branded HTML email
        html_content = render_to_string(
            "email/password_reset.html",
            {
                "first_name": user.first_name or "Customer",
                "reset_link": reset_link,
            },
        )

        # Plain text fallback
        text_content = (
            f"Hello {user.first_name or 'Customer'},\n\n"
            "We received a request to reset your password.\n\n"
            f"Use this link to reset your password:\n{reset_link}\n\n"
            "This link expires in 30 minutes.\n\n"
            "If you didn't request this, ignore this email."
        )

        email_message = EmailMultiAlternatives(
            subject="Reset Your TemmyCollection Password",
            body=text_content,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[user.email],
        )

        email_message.attach_alternative(
            html_content,
            "text/html",
        )

        email_message.send(fail_silently=False)

    except Exception:
        logger.exception("Password reset email could not be sent.")

    return Response(response_data, status=status.HTTP_200_OK)


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def confirm_password_reset(request):

    uid = request.data.get("uid")
    token = request.data.get("token")

    new_password = request.data.get("new_password")
    confirm_password = request.data.get("confirm_password")

    if not all([uid, token, new_password, confirm_password]):
        return Response(
            {"message": "All fields are required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if new_password != confirm_password:
        return Response(
            {"message": "Passwords do not match."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Decode user ID
    try:
        user_id = force_str(urlsafe_base64_decode(uid))

        user = Account.objects.get(
            pk=user_id,
            is_active=True,
            is_banned=False,
        )

    except (TypeError, ValueError, OverflowError, Account.DoesNotExist):
        return Response(
            {"message": "Invalid or expired password reset link."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Verify reset token
    if not password_reset_token_generator.check_token(user, token):
        return Response(
            {"message": "Invalid or expired password reset link."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Validate password using Django validators
    try:
        validate_password(new_password, user=user)

    except ValidationError as e:
        return Response(
            {
                "message": "Please choose a stronger password.",
                "errors": e.messages,
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Update password
    user.set_password(new_password)

    user.save(update_fields=["password"])

    return Response(
        {
            "success": True,
            "message": "Your password has been reset successfully.",
        },
        status=status.HTTP_200_OK,
    )



