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
    password2 = forms.CharField(label='Повторный пароль',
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
        fields = ('username',)

    def clean_password2(self):
        data = self.cleaned_data
        if data['password'] != data['password2']:
            raise forms.ValidationError('Пароли не совпадают')
        return data['password2']
    
    def save(self, commit=True):
        # Используем транзакцию для атомарности операций
        with transaction.atomic():
            user = super().save(commit=False)
            user.set_password(self.cleaned_data["password"])
            
            if commit:
                user.save()
                # Создаем профиль пользователя, если его нет
                from accounts.models import UserProfile
                profile, created = UserProfile.objects.get_or_create(
                    user=user,
                    defaults={
                        'user_agreement': self.cleaned_data["user_agreement"],
                        'subscription_plan': 'free',
                        'is_active': True
                    }
                )
                # Если профиль уже существовал, обновляем соглашение
                if not created:
                    profile.user_agreement = self.cleaned_data["user_agreement"]
                    profile.save()
            
            return user