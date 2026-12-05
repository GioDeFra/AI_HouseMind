package HouseMind {
    doc /* System model of HouseMind in four views: requirements, blocks, hourly cycle, device states.
     * The full list of requirements is on Confluence (02 · Requirements), the detailed architecture on 03 · Architecture.
     */

    private import ScalarValues::*;

    // ---------- 1. Requirements: the six goals and the main requirements behind each ----------

    package Requirements {
        package <'O1'> SpendLess {
            requirement <'RF-11'> planNext24h { doc /* Plan battery, heat pump and appliances for the next 24 h. */ }
            requirement <'RF-12'> giveAdvice { doc /* Turn the plan into concrete advice. */ }
            requirement <'RNF-07'> stayWithinLimits { doc /* Never go beyond device and comfort limits. */ }
            requirement <'RNF-14'> keepComfort { doc /* Saving never costs comfort the family has not accepted. */ }
        }
        package <'O2'> ReliableForecasts {
            requirement <'RF-06'> forecastSolar { doc /* Forecast solar production 2 h and 24 h ahead. */ }
            requirement <'RF-07'> forecastConsumption { doc /* Forecast home consumption 2 h and 24 h ahead. */ }
            requirement <'RF-09'> baselineFirst { doc /* Use simple rules until the model forecasts better. */ }
        }
        package <'O3'> UsefulFromDayOne {
            requirement <'RF-04'> guidedSetup { doc /* Guided setup of home, tariff and devices. */ }
            requirement <'RNF-04'> worksOffline { doc /* Keep planning without internet. */ }
            requirement <'RNF-03'> modestServer { doc /* Run on a modest home server: a plan in under 60 s. */ }
        }
        package <'O4'> UsefulNotIntrusive {
            requirement <'RF-16'> notifyWhenUseful { doc /* Alert only for a concrete action or a risk, never the same twice before a pause, none in the quiet hours. */ }
            requirement <'RF-14'> dashboard { doc /* Show consumption, production and the plan of the day. */ }
        }
        package <'O5'> LittleDataLeaves {
            requirement <'RF-01'> readLocally { doc /* Read the sensors from Home Assistant and keep them at home. */ }
            requirement <'RNF-01'> minimalContext { doc /* Send outside only the location and a minimal context for the LLM. */ }
        }
        package <'O6'> BuiltLikeAProduct {
            requirement <'RNF-10'> verifiedChanges { doc /* Every change checked by tests and CI. */ }
            requirement <'RNF-12'> privateData { doc /* Licensed data never in the repository or sent outside. */ }
        }
    }

    // ---------- 2. Blocks: HouseMind, its five modules and what is around it ----------

    package Blocks {
        private import Requirements::**;

        // What passes along each link. Inside the add-on the links travel as MQTT events
        // or REST calls between services (D-29).
        connection def Link {
            end part a;
            end part b;
        }
        connection def ReadingsAndCommands :> Link;
        connection def WeatherForecast :> Link;
        connection def Readings :> Link;
        connection def Forecasts :> Link;
        connection def Commands :> Link;
        connection def RulesAndPlan :> Link;
        connection def PlanForAnswers :> Link;
        connection def RulesAndDashboard :> Link;
        connection def QuestionsAndAnswers :> Link;
        connection def MinimalContext :> Link;
        connection def StudyDataAndModels :> Link;

        part def HomeAssistant { doc /* Sensors, devices, users and notifications of the home. */ }
        part def WeatherService { doc /* Weather forecast for the location of the home. */ }
        part def LanguageModel { doc /* LLM through an API. */ }
        part def Family { doc /* Administrator and family members. */ }
        part def TrainerPC { doc /* A PC of the family, paired once: studies the forecasts at night and replays the last year. */ }

        // The five services (D-28). Each one is its own process with its own SQLite file.
        part def Connector { doc /* Only contact with Home Assistant; weather and prices; applies the data contract. */ }
        part def Forecaster { doc /* Forecasts solar, consumption and heat pump; nightly comparison and retraining. */ }
        part def Planner { doc /* Plans the next 24 h; advice, device modes, commands and notifications. */ }
        part def Web { doc /* Dashboard, setup, rules and chat; the only entry point from the browser. */ }
        part def Assistant { doc /* Answers questions through the LLM; it commands nothing. */ }

        part home {
            part homeAssistant : HomeAssistant;
            part weatherService : WeatherService;
            part languageModel : LanguageModel;
            part family : Family;
            part trainerPC : TrainerPC;

            part houseMind {
                doc /* One Home Assistant add-on running five services. */
                part connector : Connector;
                part forecaster : Forecaster;
                part planner : Planner;
                part web : Web;
                part assistant : Assistant;

                connection : Readings connect connector to forecaster;
                connection : Forecasts connect forecaster to planner;
                connection : Commands connect planner to connector;
                connection : RulesAndPlan connect web to planner;
                connection : PlanForAnswers connect assistant to planner;
                connection : QuestionsAndAnswers connect web to assistant;

                satisfy readLocally by connector;
                satisfy worksOffline by connector;
                satisfy minimalContext by assistant;
                satisfy forecastSolar by forecaster;
                satisfy forecastConsumption by forecaster;
                satisfy baselineFirst by forecaster;
                satisfy planNext24h by planner;
                satisfy giveAdvice by planner;
                satisfy stayWithinLimits by planner;
                satisfy keepComfort by planner;
                satisfy modestServer by planner;
                satisfy notifyWhenUseful by planner;
                satisfy guidedSetup by web;
                satisfy dashboard by web;
            }

            connection : ReadingsAndCommands connect homeAssistant to houseMind.connector;
            connection : WeatherForecast connect weatherService to houseMind.connector;
            connection : MinimalContext connect houseMind.assistant to languageModel;
            connection : RulesAndDashboard connect family to houseMind.web;
            connection : StudyDataAndModels connect houseMind.forecaster to trainerPC;
        }
    }

    // ---------- 3. Hourly cycle ----------

    package Behaviour {
        action def HourlyCycle {
            doc /* Every hour, and at once when the rules change. */
            attribute automatic : Boolean;

            first start;
            then action readData { doc /* Read the sensors and the weather forecast. */ }
            then action forecast { doc /* Forecast solar and consumption for the next 24 h. */ }
            then action plan { doc /* Plan battery, heat pump and appliances. */ }
            then decide;
                if automatic then sendCommands;
                if not automatic then giveAdvice;

            action sendCommands { doc /* Automatic mode: command the devices. */ }
            then notify;
            action giveAdvice { doc /* Advice mode: the person decides. */ }
            then notify;

            action notify { doc /* Alert the family only if it is worth it. */ }
            then done;
        }

        // ---------- 4. States of a device ----------

        attribute def StartTrial;
        attribute def Confirm;
        attribute def BackToAdvice;
        attribute def ChangeByHand;
        attribute def PauseOver;
        attribute def ThreeNotFollowed;

        state def Device {
            doc /* Each device moves on its own; a person always has the last word. */
            entry; then advice;

            state advice { doc /* HouseMind proposes, the person decides. */ }
            state trial { doc /* 24 h: HouseMind shows what it would command, without commanding. */ }
            state automatic { doc /* HouseMind commands the device, within its limits. */ }
            state paused { doc /* Someone changed the device by hand: hands off for 4 h. */ }

            transition first advice accept StartTrial then trial;
            transition first trial accept Confirm then automatic;
            transition first trial accept BackToAdvice then advice;
            transition first automatic accept ChangeByHand then paused;
            transition first paused accept PauseOver then automatic;
            transition first automatic accept ThreeNotFollowed then advice;
            transition first automatic accept BackToAdvice then advice;
        }
    }
}
