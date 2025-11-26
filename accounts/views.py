from django.contrib.auth import authenticate, login, logout
from django.shortcuts import render, redirect
from accounts.forms import UserLoginForm, UserRegistrationForm
import json
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_exempt
import logging
from .models import TrafficSource

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('accounts.views')

def login_view(request):
    form = UserLoginForm(request.POST or None)
    _next = request.GET.get('next')
    
    if form.is_valid():
        username = form.cleaned_data.get('username')
        password = form.cleaned_data.get('password')
        user = authenticate(username=username, password=password)
        
        if user:
            login(request, user)
            
            # ОТМЕТКА КОНВЕРСИИ - пользователь вошел в систему
            try:
                traffic_sources = TrafficSource.objects.select_related('user').filter(
                    session_key=request.session.session_key,
                    user=user
                )
                for traffic_source in traffic_sources:
                    if not traffic_source.converted:
                        traffic_source.mark_converted()
                        logger.info(f"User {user.username} converted via login from {traffic_source.utm_source}")
            except Exception as e:
                logger.info(f"Error marking login conversion: {e}")
            
            _next = _next or '/'
            return redirect(_next)
    
    return render(request, 'accounts/login.html', {'form': form})

def logout_view(request):
    logout(request)
    return redirect('/')

def registration_view(request):
    if request.method == 'POST':
        form = UserRegistrationForm(request.POST)
        if form.is_valid():
            new_user = form.save()
            
            # ОТМЕТКА КОНВЕРСИИ - улучшенная версия
            try:
                traffic_sources = TrafficSource.objects.select_related('user').filter(
                    session_key=request.session.session_key
                )
                for traffic_source in traffic_sources:
                    if not traffic_source.converted:
                        traffic_source.user = new_user  # Привязываем пользователя
                        traffic_source.mark_converted()
                        logger.info(f"User {new_user.username} converted from {traffic_source.utm_source}")
            except Exception as e:
                logger.error(f"Error marking conversion: {e}")
            
            # Аутентификация и логин
            user = authenticate(
                username=form.cleaned_data['username'],
                password=form.cleaned_data['password']
            )
            if user:
                login(request, user)
            
            # Добавляем информацию о пробном периоде в контекст
            context = {
                'new_user': new_user,
                'trial_days': 14,
                'subscription_plan': 'Базовый'
            }
            
            return render(request, 'accounts/register_done.html', context)
        return render(request, 'accounts/register.html', {'form': form})
    else:
        form = UserRegistrationForm()
        return render(request, 'accounts/register.html', {'form': form})
    
@require_POST
@csrf_exempt
def toggle_theme(request):
    try:
        data = json.loads(request.body)
        theme = data.get('theme', 'dark')
        request.session['theme'] = theme
        return JsonResponse({'status': 'success', 'theme': theme})
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': str(e)})