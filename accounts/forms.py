from django import forms
import hashlib
from django.contrib.auth import authenticate, get_user_model, password_validation
from django.db import transaction
from django.db.models import Q

from accounts.services import normalize_email

User = get_user_model()

class UserLoginForm(forms.Form):
    username = forms.CharField(label='Логин',
                               widget=forms.TextInput(attrs={
                                   'class': 'form-control',
                                   'placeholder': 'Введите логин'
    }))
    password = forms.CharField(label='Пароль',
                               widget=forms.PasswordInput(attrs={
                                   'class': 'form-control',
                                   'placeholder': 'Введите пароль'
    }))

    def clean(self, *args, **kwargs):
        username = self.cleaned_data.get('username')
        password = self.cleaned_data.get('password')
        if username and password:
            user = User.objects.filter(Q(username__iexact=username) | Q(email__iexact=username)).order_by('id').first()
            if not user or not user.check_password(password):
                raise forms.ValidationError('Неверный логин или пароль', code='invalid_login')

            self.cleaned_data['username'] = user.username

            if not user.is_active:
                try:
                    email_verification_pending = bool(user.profile.email_verification_pending)
                except Exception:
                    email_verification_pending = False
                if email_verification_pending:
                    self.inactive_user = user
                    raise forms.ValidationError(
                        'Email не подтверждён. Проверьте почту или запросите письмо повторно.',
                        code='email_unverified',
                    )
                raise forms.ValidationError(
                    'Аккаунт отключён. Свяжитесь с поддержкой.',
                    code='account_disabled',
                )

            if not authenticate(username=user.username, password=password):
                raise forms.ValidationError('Неверный логин или пароль', code='invalid_login')
        return super().clean(*args, **kwargs)

class UserRegistrationForm(forms.ModelForm):
    legal_version = forms.CharField(widget=forms.HiddenInput)
    legal_digest = forms.CharField(widget=forms.HiddenInput)
    business_use = forms.BooleanField(required=True, label='Предпринимательская цель и полномочия')

    def clean(self):
        data = super().clean()
        from .legal import validate_acceptance
        validate_acceptance(data)
        return data

    email = forms.EmailField(label='Электронная почта',
                             required=True,
                             widget=forms.EmailInput(attrs={
                                 'class': 'form-control',
                                 'placeholder': 'Введите email'
    }))
    username = forms.CharField(label='Логин', required=False)
    first_name = forms.CharField(label='Имя', required=False)
    last_name = forms.CharField(label='Фамилия',
                                required=False,
                                widget=forms.TextInput(attrs={
                                    'class': 'form-control',
                                    'placeholder': 'Введите фамилию (необязательно)'
    }))
    password = forms.CharField(label='Пароль',
                               required=True,
                               widget=forms.PasswordInput(attrs={
                                   'class': 'form-control',
                                   'placeholder': 'Введите пароль'
    }))
    password2 = forms.CharField(label='Повторный пароль',
                               required=True,
                               widget=forms.PasswordInput(attrs={
                                   'class': 'form-control',
                                   'placeholder': 'Повторно введите пароль'
    }))

    user_agreement = forms.BooleanField(
        label='Принять пользовательское соглашение',
        required=True,
        error_messages={'required': 'Вы должны принять пользовательское соглашение'},
        widget=forms.CheckboxInput(attrs={
            'class': 'form-check-input',
        })
    )

    class Meta:
        model = User
        fields = ('username', 'email', 'first_name', 'last_name')

    def clean_email(self):
        email = normalize_email(self.cleaned_data.get('email'))
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('Пользователь с таким email уже существует')
        return email

    def clean_username(self):
        # ModelForm cleans username before email. Public signup supplies only
        # email/password, so cleaned_data['email'] is not available here yet.
        username = (self.cleaned_data.get('username') or normalize_email(self.data.get('email', ''))).strip().lower()
        if len(username) > User._meta.get_field('username').max_length:
            username = 'u-' + hashlib.sha256(username.encode('utf-8')).hexdigest()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError('Пользователь с таким логином уже существует')
        return username

    def clean_password2(self):
        data = self.cleaned_data
        password = data.get('password')
        password2 = data.get('password2')
        if password != password2:
            raise forms.ValidationError('Пароли не совпадают')
        candidate = User(
            username=data.get('username', ''),
            email=data.get('email', ''),
            first_name=data.get('first_name', ''),
            last_name=data.get('last_name', ''),
        )
        password_validation.validate_password(password, candidate)
        return password2
    
    def save(self, commit=True):
        # Используем транзакцию для атомарности операций
        with transaction.atomic():
            user = super().save(commit=False)
            user.email = self.cleaned_data['email']
            user.first_name = self.cleaned_data['first_name']
            user.last_name = self.cleaned_data['last_name']
            user.is_active = False
            user.set_password(self.cleaned_data["password"])
            
            if commit:
                user.save()
                # Создаем профиль пользователя, если его нет
                from accounts.models import UserProfile
                profile, created = UserProfile.objects.get_or_create(
                    user=user,
                    defaults={
                        'user_agreement': self.cleaned_data["user_agreement"],
                        'subscription_plan': 'trial',
                        'is_active': True,
                        'email_verification_pending': True,
                    }
                )
                # Если профиль уже существовал, обновляем соглашение
                if not created:
                    profile.user_agreement = self.cleaned_data["user_agreement"]
                    profile.subscription_plan = 'trial'
                    profile.email_verification_pending = True
                    profile.save()

                # АКТИВАЦИЯ ПОДПИСКИ НА 14 ДНЕЙ
                self.activate_trial_subscription(user)
            
            return user
        
    def activate_trial_subscription(self, user):
        """Активирует пробную подписку на 14 дней для нового пользователя"""
        from accounts.models import Subscription
        from django.utils import timezone
        from datetime import timedelta
        
        # Устанавливаем дату окончания подписки (текущее время + 14 дней)
        end_date = timezone.now() + timedelta(days=14)
        
        # Создаем подписку
        subscription, created = Subscription.objects.get_or_create(
            user=user,
            defaults={
                'plan': 'trial',
                'end_date': end_date,
                'is_active': True
            }
        )
        
        # Обновляем профиль пользователя
        profile = user.profile
        profile.subscription_plan = 'trial'
        profile.subscription_end = end_date
        profile.save()
        
        return subscription
