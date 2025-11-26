from django import forms
from django.contrib.auth import get_user_model, authenticate
from django.contrib.auth.hashers import check_password
from django.db import transaction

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
            qs = User.objects.filter(username=username)
            if not qs.exists():
                raise forms.ValidationError('Такого пользователя не существует')
            
            user = qs.first()
            if not user.is_active:
                raise forms.ValidationError('Ваш аккаунт не активирован. Обратитесь к администратору.')
            
            if not check_password(password, user.password):
                raise forms.ValidationError('Неверный пароль')
                
            user = authenticate(username=username, password=password)
            if not user:
                raise forms.ValidationError('Данный пользователь не активен')
        return super().clean(*args, **kwargs)

class UserRegistrationForm(forms.ModelForm):
    email = forms.EmailField(label='Электронная почта',
                             required=True,
                             widget=forms.EmailInput(attrs={
                                 'class': 'form-control',
                                 'placeholder': 'Введите email'
    }))
    username = forms.CharField(label='Логин',
                               required=True,
                               widget=forms.TextInput(attrs={
                                   'class': 'form-control',
                                   'placeholder': 'Введите логин'
    }))
    first_name = forms.CharField(label='Имя',
                                 required=True,
                                 widget=forms.TextInput(attrs={
                                     'class': 'form-control',
                                     'placeholder': 'Введите имя'
    }))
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
        email = self.cleaned_data.get('email')
        if User.objects.filter(email=email).exists():
            raise forms.ValidationError('Пользователь с таким email уже существует')
        return email

    def clean_username(self):
        username = self.cleaned_data.get('username')
        if User.objects.filter(username=username).exists():
            raise forms.ValidationError('Пользователь с таким логином уже существует')
        return username

    def clean_password2(self):
        data = self.cleaned_data
        if data['password'] != data['password2']:
            raise forms.ValidationError('Пароли не совпадают')
        return data['password2']
    
    def save(self, commit=True):
        # Используем транзакцию для атомарности операций
        with transaction.atomic():
            user = super().save(commit=False)
            user.email = self.cleaned_data['email']
            user.first_name = self.cleaned_data['first_name']
            user.last_name = self.cleaned_data['last_name']
            user.set_password(self.cleaned_data["password"])
            
            if commit:
                user.save()
                # Создаем профиль пользователя, если его нет
                from accounts.models import UserProfile
                profile, created = UserProfile.objects.get_or_create(
                    user=user,
                    defaults={
                        'user_agreement': self.cleaned_data["user_agreement"],
                        'subscription_plan': 'beginner',
                        'is_active': True
                    }
                )
                # Если профиль уже существовал, обновляем соглашение
                if not created:
                    profile.user_agreement = self.cleaned_data["user_agreement"]
                    profile.subscription_plan = 'beginner'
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
                'plan': 'beginner',
                'end_date': end_date,
                'is_active': True
            }
        )
        
        # Обновляем профиль пользователя
        profile = user.profile
        profile.subscription_plan = 'beginner'
        profile.subscription_end = end_date
        profile.save()
        
        return subscription